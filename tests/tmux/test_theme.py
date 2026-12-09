"""Unit tests for theme_ping.sh, theme_listeners.sh, theme_osc11.sh, and agent theme hooks."""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.common import TMUX_DIR, TMUX_SCRIPTS_DIR, wait_for
from tests.tmux.helpers import TmuxIsoTestCase, ps_snap, reap_pids_from_file

THEME_PING_SH = TMUX_SCRIPTS_DIR / "theme_ping.sh"
THEME_LISTENERS_SH = TMUX_SCRIPTS_DIR / "theme_listeners.sh"
THEME_OSC11_SH = TMUX_SCRIPTS_DIR / "theme_osc11.sh"
AGY_THEME_SH = TMUX_DIR / "agents" / "agy_theme.sh"
CLAUDE_THEME_SH = TMUX_DIR / "agents" / "claude_theme.sh"


class TestThemePingAndListeners(TmuxIsoTestCase):
    iso_prefix = "tmux_theme_"

    def setUp(self) -> None:
        super().setUp()
        self.pid_file = self.iso.root / "listener.pids"
        self.addCleanup(reap_pids_from_file, self.pid_file)

    def _mock_tmux(self, *, adapters: str = "", listeners: str = "", clients: str = "") -> None:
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
            f'#!/usr/bin/env bash\necho $$ >> "{self.pid_file}"\nprintf \'%s|%s|%s\\n\' "$(basename "$0")" "$1" "$TMUX_CONF_DIR" >> "{out_file}"\n',
            encoding="utf-8",
        )
        path.chmod(0o755)
        return path

    def test_theme_ping_valid_invalid_unset_xdg_and_failures(self) -> None:
        log = self.iso.root / "ping_listener.log"
        listener = self._make_recording_listener(self.iso.root / "l.sh", log)
        self._mock_tmux(listeners=str(listener))

        for bad in ([], [""], ["LIGHT"], ["auto"], ["dark "]):
            with self.subTest(bad=bad):
                self.assertEqual(self.run_sh(THEME_PING_SH, bad).returncode, 1)
                self.assertFalse((self.iso.state / "tmux-theme").exists())
                self.assertFalse(log.exists())

        for idx, mode in enumerate(("light", "dark"), 1):
            r = self.run_sh(THEME_PING_SH, [mode])
            self.assertEqual(r.returncode, 0, r.stderr)
            state_file = self.iso.state / "tmux-theme"
            self.assertEqual((state_file.read_text(encoding="utf-8"), state_file.stat().st_mode & 0o777), (f"{mode}\n", 0o644))
            self.assertTrue(wait_for(lambda n=idx: log.exists() and len(log.read_text().splitlines()) >= n, timeout=3.0))
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), [f"l.sh|light|{TMUX_DIR}", f"l.sh|dark|{TMUX_DIR}"])

        self.iso.clear_calls()
        blocker = self.iso.root / "not_a_dir"
        blocker.write_text("x", encoding="utf-8")
        self.assertEqual(self.run_sh(THEME_PING_SH, ["light"], extra_env={"XDG_STATE_HOME": str(blocker)}).returncode, 1)
        self.assertEqual(self.iso.read_calls("tmux"), [])

        r_def = self.run_sh(THEME_PING_SH, ["light"], extra_env={"XDG_STATE_HOME": None})
        self.assertEqual(r_def.returncode, 0, r_def.stderr)
        self.assertEqual((self.iso.home / ".local" / "state" / "tmux-theme").read_text(encoding="utf-8"), "light\n")
        self.assertTrue(wait_for(lambda: len(log.read_text().splitlines()) >= 3, timeout=3.0))

        bad_state = self.iso.root / "state_bad_lock"
        bad_state.mkdir()
        (bad_state / "tmux-locks").write_text("blocker", encoding="utf-8")
        self.assertEqual(self.run_sh(THEME_PING_SH, ["dark"], extra_env={"XDG_STATE_HOME": str(bad_state)}).returncode, 1)
        self.assertEqual((bad_state / "tmux-theme").read_text(encoding="utf-8"), "dark\n")

    def test_theme_ping_client_tty_osc_guards_and_nonblocking(self) -> None:
        osc_query = b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\"
        self._mock_tmux()

        # 1. Real sleep: detached subshell returns immediately without blocking caller, then writes OSC 10/11 + retry
        real_tty = self.iso.root / "real_tty"
        real_tty.write_bytes(b"")
        t0 = time.monotonic()
        r = self.run_sh(THEME_PING_SH, ["dark", str(real_tty)])
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertLess(time.monotonic() - t0, 0.4)
        self.assertTrue(wait_for(lambda: real_tty.read_bytes() == osc_query * 2, timeout=3.0))

        # 2. Instant sleep shim for tty vanish TOCTOU, unwritable/missing tty guards, spaces, and error propagation
        gate = self.iso.root / "sleep.gate"
        sleep_called = self.iso.root / "sleep.called"
        self.iso.add_script_shim(
            "sleep",
            f'#!/usr/bin/env bash\necho $$ >> "{self.pid_file}"\ntouch "{sleep_called}"\nfor _ in $(seq 1 200); do [[ -e "{gate}" ]] && break; /bin/sleep 0.01; done\n',
        )
        vanish = self.iso.root / "vanish_tty"
        vanish.write_bytes(b"")
        self.assertEqual(self.run_sh(THEME_PING_SH, ["light", str(vanish)]).returncode, 0)
        self.assertTrue(wait_for(sleep_called.exists, timeout=2.0))
        vanish.unlink()
        gate.touch()
        time.sleep(0.05)
        self.assertFalse(vanish.exists())

        self.iso.add_script_shim("sleep", f'#!/usr/bin/env bash\ntouch "{sleep_called}"\n')
        missing_tty = self.iso.root / "no_such_tty"
        unwritable: list[str] = ["", str(missing_tty), str(self.iso.root)]
        ro_tty: Path | None = None
        if os.geteuid() != 0:
            ro_tty = self.iso.root / "ro_tty"
            ro_tty.write_bytes(b"")
            ro_tty.chmod(0o444)
            self.addCleanup(lambda: ro_tty.chmod(0o644) if ro_tty and ro_tty.exists() else None)
            unwritable.append(str(ro_tty))
        for tty_arg in unwritable:
            sleep_called.unlink(missing_ok=True)
            r_skip = self.run_sh(THEME_PING_SH, ["dark", tty_arg])
            self.assertEqual((r_skip.returncode, r_skip.stderr), (0, ""))
            self.assertFalse(sleep_called.exists())
        self.assertFalse(missing_tty.exists())

        valid_tty = self.iso.root / "valid_tty"
        valid_tty.write_bytes(b"")
        sleep_called.unlink(missing_ok=True)
        self.assertEqual(self.run_sh(THEME_PING_SH, ["bogus", str(valid_tty)]).returncode, 1)
        self.assertFalse(sleep_called.exists())

        spaced_tty = self.iso.root / "client tty (1)"
        spaced_tty.write_bytes(b"")
        self.assertEqual(self.run_sh(THEME_PING_SH, ["dark", str(spaced_tty)]).returncode, 0)
        self.assertTrue(wait_for(lambda: spaced_tty.read_bytes() == osc_query * 2, timeout=2.0))

    def test_theme_listeners_precedence_whitespace_and_error_paths(self) -> None:
        desired = self.iso.state / "tmux-locks" / "desired-theme"

        self._mock_tmux(clients="dark\n")
        (self.iso.state / "theme").write_text("solarized-dark\n", encoding="utf-8")
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH, ["light"]).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")
        self.assertFalse(any(c["argv"][0] == "list-clients" for c in self.iso.read_calls("tmux")))
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH, ["invalid"]).returncode, 1)

        for raw in ("solarized-light", "solarized-light \r\n", "  solarized-light\t\r", "solarized-light \t \n"):
            (self.iso.state / "theme").write_text(raw, encoding="utf-8")
            self._mock_tmux(clients="dark\n")
            self.assertEqual(self.run_sh(THEME_LISTENERS_SH).returncode, 0)
            self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")

        for ws in ("   \t\r\n", "   "):
            (self.iso.state / "theme").write_text(ws, encoding="utf-8")
            (self.iso.state / "tmux-theme").write_text("dark\n", encoding="utf-8")
            self._mock_tmux(clients="light\n")
            self.assertEqual(self.run_sh(THEME_LISTENERS_SH).returncode, 0)
            self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")

        (self.iso.state / "theme").write_text("gruvbox\n", encoding="utf-8")
        self._mock_tmux(clients="light\n")
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "dark")

        if os.geteuid() != 0:
            theme_file = self.iso.state / "theme"
            theme_file.write_text("solarized-light\n", encoding="utf-8")
            theme_file.chmod(0o000)
            self.addCleanup(lambda: theme_file.chmod(0o644) if theme_file.exists() else None)
            self._mock_tmux(clients="dark\n")
            self.assertEqual(self.run_sh(THEME_LISTENERS_SH).returncode, 0)
            self.assertEqual(desired.read_text(encoding="utf-8").strip(), "dark")
            theme_file.chmod(0o644)

        (self.iso.state / "theme").write_text("", encoding="utf-8")
        (self.iso.state / "tmux-theme").write_text("dark\n", encoding="utf-8")
        self._mock_tmux(clients="unknown\nlight\ndark\n")
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")

        self._mock_tmux(clients="unknown\n")
        (self.iso.state / "tmux-theme").write_text("light", encoding="utf-8")
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")

        (self.iso.state / "theme").unlink()
        (self.iso.state / "tmux-theme").write_text("bogus\n", encoding="utf-8")
        self._mock_tmux(clients="")
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "dark")

        (self.iso.state / "tmux-theme").unlink()
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "dark")

        home_state = self.iso.home / ".local" / "state"
        home_state.mkdir(parents=True, exist_ok=True)
        (home_state / "theme").write_text("solarized-light\n", encoding="utf-8")
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH, extra_env={"XDG_STATE_HOME": None}).returncode, 0)
        self.assertEqual((home_state / "tmux-locks" / "desired-theme").read_text(encoding="utf-8").strip(), "light")

        blocker = self.iso.root / "xdg_file"
        blocker.write_text("x", encoding="utf-8")
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH, ["light"], extra_env={"XDG_STATE_HOME": str(blocker)}).returncode, 1)

    def test_theme_listeners_discovery_dedup_env_and_noise_suppression(self) -> None:
        log = self.iso.root / "disc.log"
        ad1 = self.iso.root / "alpha.sh"
        ad1.write_text("", encoding="utf-8")
        th1 = self._make_recording_listener(self.iso.root / "alpha_theme.sh", log)
        ad_no_th = self.iso.root / "plain.sh"
        ad_no_th.write_text("", encoding="utf-8")
        extra = self._make_recording_listener(self.iso.root / "extra.sh", log)
        noisy_marker = self.iso.root / "noisy.done"
        noisy = self.iso.root / "noisy.sh"
        noisy.write_text(f'#!/usr/bin/env bash\necho $$ >> "{self.pid_file}"\necho "NOISY_OUT"\necho "NOISY_ERR" >&2\ntouch "{noisy_marker}"\n', encoding="utf-8")
        noisy.chmod(0o755)

        extra_listeners = [str(th1), str(extra), str(extra), str(noisy)]
        if os.geteuid() != 0:
            unreadable = self._make_recording_listener(self.iso.root / "secret.sh", log)
            unreadable.chmod(0o000)
            self.addCleanup(lambda: unreadable.chmod(0o644) if unreadable.exists() else None)
            extra_listeners.append(str(unreadable))

        self._mock_tmux(adapters=f"{ad1} {ad1} {ad_no_th}", listeners=" ".join(extra_listeners))
        res = self.run_sh(THEME_LISTENERS_SH, ["light"])
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        self.assertTrue(wait_for(noisy_marker.exists, timeout=3.0))
        self.assertTrue(wait_for(lambda: log.exists() and len(log.read_text().splitlines()) == 2, timeout=3.0))
        self.assertEqual(sorted(log.read_text(encoding="utf-8").splitlines()), [f"alpha_theme.sh|light|{TMUX_DIR}", f"extra.sh|light|{TMUX_DIR}"])

    def test_theme_listeners_latest_wins_serialization_and_parallel_distinct(self) -> None:
        entered1, release1, guard, overlap = self.iso.root / "entered1", self.iso.root / "release1", self.iso.root / "active.guard", self.iso.root / "overlap.err"
        results, fast_log = self.iso.root / "results.log", self.iso.root / "fast.log"
        gated = self.iso.root / "gated_theme.sh"
        gated.write_text(
            f"""#!/usr/bin/env bash
echo $$ >> "{self.pid_file}"
if ! mkdir "{guard}" 2>/dev/null; then echo OVERLAP >> "{overlap}"; exit 1; fi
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
        fast = self._make_recording_listener(self.iso.root / "fast_theme.sh", fast_log)
        self._mock_tmux(listeners=f"{gated} {fast}")

        self.assertEqual(self.run_sh(THEME_LISTENERS_SH, ["light"]).returncode, 0)
        self.assertTrue(wait_for(entered1.exists, timeout=3.0))
        self.assertTrue(wait_for(lambda: fast_log.exists() and len(fast_log.read_text().splitlines()) == 1, timeout=3.0))
        self.assertFalse(results.exists())

        for mode in ("dark", "light", "dark"):
            self.assertEqual(self.run_sh(THEME_LISTENERS_SH, [mode]).returncode, 0)
        self.assertTrue(wait_for(lambda: len(fast_log.read_text().splitlines()) == 4, timeout=3.0))

        release1.touch()
        self.assertTrue(wait_for(lambda: results.exists() and len(results.read_text().splitlines()) == 4, timeout=5.0))
        self.assertFalse(overlap.exists())
        runs = results.read_text(encoding="utf-8").splitlines()
        self.assertEqual((runs[0], runs[1:]), ("light", ["dark", "dark", "dark"]))

    def test_theme_listeners_corrupt_desired_theme_mid_lock_fallback(self) -> None:
        entered, release, results = self.iso.root / "corrupt_entered", self.iso.root / "corrupt_release", self.iso.root / "corrupt_results.log"
        gated = self.iso.root / "corrupt_gated.sh"
        gated.write_text(
            f"""#!/usr/bin/env bash
echo $$ >> "{self.pid_file}"
if [[ ! -e "{entered}" ]]; then
  touch "{entered}"
  for _ in $(seq 1 300); do [[ -e "{release}" ]] && break; sleep 0.01; done
fi
echo "$1" >> "{results}"
""",
            encoding="utf-8",
        )
        gated.chmod(0o755)
        self._mock_tmux(listeners=str(gated))
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH, ["light"]).returncode, 0)
        self.assertTrue(wait_for(entered.exists, timeout=3.0))
        self.assertEqual(self.run_sh(THEME_LISTENERS_SH, ["dark"]).returncode, 0)
        (self.iso.state / "tmux-locks" / "desired-theme").write_text("corrupted-value\n", encoding="utf-8")
        release.touch()
        self.assertTrue(wait_for(lambda: results.exists() and len(results.read_text().splitlines()) == 2, timeout=5.0))
        self.assertEqual(results.read_text(encoding="utf-8").splitlines(), ["light", "dark"])


class TestThemeOsc11(TmuxIsoTestCase):
    iso_prefix = "tmux_osc11_"

    def test_validation_errors(self) -> None:
        ad = self.iso.root / "claude.sh"
        ad.write_text("", encoding="utf-8")
        self.iso.add_dispatcher("tmux", default={"stdout": "#fdf6e3\n", "rc": 0})
        bad_list: list[list[str]] = [[], ["blue", str(ad)], ["DARK", str(ad)], ["light", str(self.iso.root / "missing.sh")]]
        if os.geteuid() != 0:
            unreadable = self.iso.root / "unreadable.sh"
            unreadable.write_text("", encoding="utf-8")
            unreadable.chmod(0o000)
            self.addCleanup(lambda: unreadable.chmod(0o644) if unreadable.exists() else None)
            bad_list.append(["light", str(unreadable)])
        for bad_args in bad_list:
            self.assertEqual(self.run_sh(THEME_OSC11_SH, bad_args).returncode, 1)

        for bad_color in ("", "#fff", "fdf6e3", "#gggggg", "#fdf6e300"):
            self.iso.add_dispatcher("tmux", rules=[{"exact": ["show", "-gv", "@theme_bg_light"], "stdout": bad_color + "\n", "rc": 0}])
            self.assertEqual(self.run_sh(THEME_OSC11_SH, ["light", str(ad)]).returncode, 1)

    def test_osc11_empty_panes_zero_match_and_duplicate_tty_dedup(self) -> None:
        claude_ad = TMUX_DIR / "agents" / "claude.sh"
        self.iso.add_dispatcher("tmux", rules=[{"exact": ["show", "-gv", "@theme_bg_light"], "stdout": "#fdf6e3\n", "rc": 0}, {"prefix": ["list-panes"], "stdout": "", "rc": 0}])
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        self.assertEqual(self.run_sh(THEME_OSC11_SH, ["light", str(claude_ad)]).returncode, 0)
        self.assertEqual(self.iso.read_calls("ps"), [])
        self.assertFalse(any(c["argv"][0] == "if-shell" for c in self.iso.read_calls("tmux")))

        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@theme_bg_light"], "stdout": "#fdf6e3\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "%1 100 /dev/ttys001 0\n%2 200 /dev/ttys001 0\n%3 300 /dev/ttys002 0\n", "rc": 0},
            ],
        )
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 100 ttys001 -zsh\n200 1 200 200 ttys001 -zsh\n300 1 300 300 ttys002 -zsh\n", "rc": 0})
        self.assertEqual(self.run_sh(THEME_OSC11_SH, ["light", str(claude_ad)]).returncode, 0)
        ps_calls = self.iso.read_calls("ps")
        self.assertEqual(len(ps_calls), 1)
        self.assertIn("ttys001,ttys002", ps_calls[0]["argv"])
        self.assertFalse(any(c["argv"][0] == "if-shell" for c in self.iso.read_calls("tmux")))

    def test_osc11_hex_encoding_copy_mode_guard_and_builtin_adapters(self) -> None:
        claude_ad = TMUX_DIR / "agents" / "claude.sh"
        agy_ad = TMUX_DIR / "agents" / "agy.sh"

        # All panes in copy-mode -> 0 ps calls, 0 if-shell
        self.iso.add_dispatcher("tmux", rules=[{"exact": ["show", "-gv", "@theme_bg_light"], "stdout": "#fdf6e3\n", "rc": 0}, {"prefix": ["list-panes"], "stdout": "%1 100 /dev/ttys001 1\n", "rc": 0}])
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        self.assertEqual(self.run_sh(THEME_OSC11_SH, ["light", str(claude_ad)]).returncode, 0)
        self.assertEqual(self.iso.read_calls("ps"), [])

        # Mixed panes: copy-mode skipped, matching claude sent batched OSC11
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@theme_bg_light"], "stdout": "#AbCdEf\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "%1 100 /dev/ttys001 0\n%2 200 /dev/ttys002 1\n%3 300 /dev/ttys003 0\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        self.iso.add_dispatcher(
            "ps",
            default={"stdout": ps_snap(["100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 /usr/local/bin/claude", "300 1 300 301 ttys003 -zsh", "301 300 301 301 ttys003 myclaude"]), "rc": 0},
        )
        self.assertEqual(self.run_sh(THEME_OSC11_SH, ["light", str(claude_ad)]).returncode, 0)
        expected_hex = " ".join(f"{b:02x}" for b in b"\x1b]11;rgb:AbAb/CdCd/EfEf\x1b\\")
        send_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "if-shell"]
        self.assertEqual(send_calls, [["if-shell", "-t", "%1", "-F", "#{!:#{pane_in_mode}}", f"send-keys -t '%1' -H {expected_hex}"]])

        # agy dark mode
        self.iso.clear_calls()
        self.iso.add_dispatcher("tmux", rules=[{"exact": ["show", "-gv", "@theme_bg_dark"], "stdout": "#002b36\n", "rc": 0}, {"prefix": ["list-panes"], "stdout": "%1 100 /dev/ttys001 0\n", "rc": 0}])
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 agy\n", "rc": 0})
        self.assertEqual(self.run_sh(THEME_OSC11_SH, ["dark", str(agy_ad)]).returncode, 0)
        expected_dark = " ".join(f"{b:02x}" for b in b"\x1b]11;rgb:0000/2b2b/3636\x1b\\")
        send_dark = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "if-shell"]
        self.assertEqual(send_dark, [["if-shell", "-t", "%1", "-F", "#{!:#{pane_in_mode}}", f"send-keys -t '%1' -H {expected_dark}"]])

    def test_custom_adapter_parallel_dispatch_and_env(self) -> None:
        env_log = self.iso.root / "custom_env.log"
        custom = self.iso.root / "custom_agent.sh"
        custom.write_text(f'#!/usr/bin/env bash\nprintf \'%s|%s|%s|%s|%s\\n\' "$1" "$2" "$3" "$TMUX_CONF_DIR" "${{TMUX_PROC_SNAPSHOT:+SNAP}}" >> "{env_log}"\n[[ $1 == 100 ]] && echo "[Custom]"\n', encoding="utf-8")
        custom.chmod(0o755)
        self.iso.add_dispatcher(
            "tmux",
            rules=[{"exact": ["show", "-gv", "@theme_bg_dark"], "stdout": "#002b36\n", "rc": 0}, {"prefix": ["list-panes"], "stdout": "%1 100 /dev/ttys001 0\n%2 200 /dev/ttys002 0\n", "rc": 0}],
            default={"stdout": "", "rc": 0},
        )
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 100 ttys001 custom\n", "rc": 0})
        self.assertEqual(self.run_sh(THEME_OSC11_SH, ["dark", str(custom)], extra_env={"TMUX_CONF_DIR": "/custom/conf"}).returncode, 0)
        logged = env_log.read_text(encoding="utf-8")
        self.assertIn("100|/dev/ttys001|50|/custom/conf|SNAP", logged)
        self.assertIn("200|/dev/ttys002|50|/custom/conf|SNAP", logged)

        env_log.unlink()
        self.assertEqual(self.run_sh(THEME_OSC11_SH, ["dark", str(custom)], extra_env={"TMUX_CONF_DIR": None}).returncode, 0)
        self.assertIn(f"100|/dev/ttys001|50|{TMUX_DIR}|SNAP", env_log.read_text(encoding="utf-8"))


class _AgentThemeHookBase(TmuxIsoTestCase):
    def _assert_common_guards(self, script: Path, env_var: str, default_subpath: Path, *, missing_py_rc: int) -> Path:
        cfg_dir = self.iso.root / f"cfg_{script.stem}"
        for bad in ([], [""], ["LIGHT"], ["auto"], ["dark "]):
            self.assertEqual(self.run_sh(script, bad, extra_env={env_var: str(cfg_dir)}).returncode, 1)

        r_missing = self.run_sh(script, ["light"], extra_env={env_var: str(cfg_dir)})
        self.assertEqual((r_missing.returncode, r_missing.stdout, r_missing.stderr), (0, "", ""))
        self.assertFalse(cfg_dir.exists())

        default_dir = self.iso.home / default_subpath
        self.assertEqual(self.run_sh(script, ["light"], extra_env={env_var: None}).returncode, 0)
        self.assertFalse(default_dir.exists())

        cfg_dir.mkdir()
        no_py = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=False)
        self.assertEqual(self.run_sh(script, ["light"], extra_env={env_var: str(cfg_dir)}, path=no_py).returncode, missing_py_rc)
        return cfg_dir


class TestAgyThemeHook(_AgentThemeHookBase):
    iso_prefix = "tmux_agy_theme_"

    def test_agy_theme_lifecycle_and_errors(self) -> None:
        cfg_dir = self._assert_common_guards(AGY_THEME_SH, "AGY_CONFIG_DIR", Path(".gemini/antigravity-cli"), missing_py_rc=1)
        settings = cfg_dir / "settings.json"
        self.assertFalse(settings.exists())

        self.assertEqual(self.run_sh(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"colorScheme": "solarized light"})

        settings.write_text(json.dumps({"other": 42, "nested": {"k": "v"}, "colorScheme": "solarized light"}) + "\n", encoding="utf-8")
        settings.chmod(0o640)
        self.assertEqual(self.run_sh(AGY_THEME_SH, ["dark"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"other": 42, "nested": {"k": "v"}, "colorScheme": "solarized dark"})
        self.assertEqual(settings.stat().st_mode & 0o777, 0o640)

        ino = settings.stat().st_ino
        self.assertEqual(self.run_sh(AGY_THEME_SH, ["dark"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(settings.stat().st_ino, ino)

        for raw in ("{not valid json", "[1, 2, 3]\n"):
            settings.write_text(raw, encoding="utf-8")
            self.assertEqual(self.run_sh(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}).returncode, 1)
            self.assertEqual(settings.read_text(encoding="utf-8"), raw)

        if os.geteuid() != 0:
            settings.write_text('{"colorScheme": "solarized dark"}\n', encoding="utf-8")
            settings.chmod(0o000)
            self.addCleanup(lambda: settings.chmod(0o644) if settings.exists() else None)
            self.assertEqual(self.run_sh(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}).returncode, 1)
            settings.chmod(0o644)

        default_dir = self.iso.home / ".gemini" / "antigravity-cli"
        default_dir.mkdir(parents=True)
        self.assertEqual(self.run_sh(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": None}).returncode, 0)
        self.assertEqual(json.loads((default_dir / "settings.json").read_text(encoding="utf-8")), {"colorScheme": "solarized light"})

    def test_agy_theme_adaptive_auto_configure_preserve_and_version_fallback(self) -> None:
        cfg_dir = self.iso.root / "cfg_agy_adaptive"
        cfg_dir.mkdir()
        settings = cfg_dir / "settings.json"
        env = {"AGY_CONFIG_DIR": str(cfg_dir)}

        # 1. Existing adaptive config is never clobbered even with no agy on PATH (bare Dock PATH);
        #    missing light/dark sub-schemes default to solarized while custom ones stay intact.
        settings.write_text(json.dumps({"colorScheme": "adaptive", "darkColorScheme": "tokyo night"}) + "\n", encoding="utf-8")
        self.assertEqual(self.run_sh(AGY_THEME_SH, ["light"], extra_env=env).returncode, 0)
        self.assertEqual(
            json.loads(settings.read_text(encoding="utf-8")),
            {"colorScheme": "adaptive", "lightColorScheme": "solarized light", "darkColorScheme": "tokyo night"},
        )
        ino = settings.stat().st_ino
        self.assertEqual(self.run_sh(AGY_THEME_SH, ["dark"], extra_env=env).returncode, 0)
        self.assertEqual(settings.stat().st_ino, ino)

        # 2. Old agy (< 1.5.23) stays on legacy solarized light/dark (avoids Settings Error screen).
        self.iso.add_script_shim("agy", "#!/bin/sh\necho '1.5.22'\n")
        settings.unlink()
        self.assertEqual(self.run_sh(AGY_THEME_SH, ["dark"], extra_env=env).returncode, 0)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"colorScheme": "solarized dark"})

        # 3. agy >= 1.5.23 migrates legacy solarized -> adaptive + solarized light/dark,
        #    preserves other keys & permissions, is idempotent, and respects custom /config choices.
        self.iso.add_script_shim("agy", "#!/bin/sh\necho '1.5.23'\n")
        settings.write_text(json.dumps({"other": 7, "colorScheme": "solarized dark"}) + "\n", encoding="utf-8")
        settings.chmod(0o640)
        self.assertEqual(self.run_sh(AGY_THEME_SH, ["light"], extra_env=env).returncode, 0)
        self.assertEqual(
            json.loads(settings.read_text(encoding="utf-8")),
            {
                "other": 7,
                "colorScheme": "adaptive",
                "lightColorScheme": "solarized light",
                "darkColorScheme": "solarized dark",
            },
        )
        self.assertEqual(settings.stat().st_mode & 0o777, 0o640)
        ino = settings.stat().st_ino
        self.assertEqual(self.run_sh(AGY_THEME_SH, ["dark"], extra_env=env).returncode, 0)
        self.assertEqual(settings.stat().st_ino, ino)

        # Custom non-solarized scheme is preserved (like claude_theme.sh).
        settings.write_text(json.dumps({"colorScheme": "tokyo night"}) + "\n", encoding="utf-8")
        ino = settings.stat().st_ino
        self.assertEqual(self.run_sh(AGY_THEME_SH, ["light"], extra_env=env).returncode, 0)
        self.assertEqual(settings.stat().st_ino, ino)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"colorScheme": "tokyo night"})

        # 4. ~/.local/bin/agy fallback works even when agy is not on PATH (Dock-launched Alacritty).
        (self.iso.bin_dir / "agy").unlink()
        local_bin = self.iso.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        local_agy = local_bin / "agy"
        local_agy.write_text("#!/bin/sh\necho '1.5.27'\n", encoding="utf-8")
        local_agy.chmod(0o755)
        settings.unlink()
        self.assertEqual(self.run_sh(AGY_THEME_SH, ["dark"], extra_env=env).returncode, 0)
        self.assertEqual(
            json.loads(settings.read_text(encoding="utf-8")),
            {
                "colorScheme": "adaptive",
                "lightColorScheme": "solarized light",
                "darkColorScheme": "solarized dark",
            },
        )


class TestClaudeThemeHook(_AgentThemeHookBase):
    iso_prefix = "tmux_claude_theme_"

    def test_claude_theme_terminal_json_settings_and_errors(self) -> None:
        cfg_dir = self._assert_common_guards(CLAUDE_THEME_SH, "CLAUDE_CONFIG_DIR", Path(".claude"), missing_py_rc=0)
        themes_dir = cfg_dir / "themes"
        term_json = themes_dir / "terminal.json"
        settings = cfg_dir / "settings.json"

        # Missing python3 still wrote terminal.json (0644) without touching settings.json
        self.assertEqual((term_json.read_text(encoding="utf-8"), term_json.stat().st_mode & 0o777), ('{"name": "Terminal", "base": "light"}\n', 0o644))
        self.assertFalse(settings.exists())
        ino_t = term_json.stat().st_ino
        self.assertEqual(self.run_sh(CLAUDE_THEME_SH, ["light"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(term_json.stat().st_ino, ino_t)

        # Merge preserving existing keys & mode 0600
        settings.write_text(json.dumps({"model": "opus", "nested": {"a": 1}}) + "\n", encoding="utf-8")
        settings.chmod(0o600)
        self.assertEqual(self.run_sh(CLAUDE_THEME_SH, ["dark"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"model": "opus", "nested": {"a": 1}, "theme": "custom:terminal"})
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual(term_json.read_text(encoding="utf-8"), '{"name": "Terminal", "base": "dark"}\n')

        # Existing non-terminal theme preserved while terminal.json updates
        settings.write_text(json.dumps({"theme": "dark", "keep": True}) + "\n", encoding="utf-8")
        ino_s = settings.stat().st_ino
        self.assertEqual(self.run_sh(CLAUDE_THEME_SH, ["light"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual((settings.stat().st_ino, json.loads(settings.read_text(encoding="utf-8"))), (ino_s, {"theme": "dark", "keep": True}))

        # Malformed JSON, array, unreadable settings.json still exit 0 and update terminal.json
        for content in ("{bad json", '["x"]\n'):
            settings.write_text(content, encoding="utf-8")
            self.assertEqual(self.run_sh(CLAUDE_THEME_SH, ["dark"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
            self.assertEqual(settings.read_text(encoding="utf-8"), content)
        if os.geteuid() != 0:
            settings.write_text('{"keep": 1}\n', encoding="utf-8")
            settings.chmod(0o000)
            self.addCleanup(lambda: settings.chmod(0o644) if settings.exists() else None)
            self.assertEqual(self.run_sh(CLAUDE_THEME_SH, ["light"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
            settings.chmod(0o644)

        # Blocked themes path -> exit 1
        blk_dir = self.iso.root / "blk_claude"
        blk_dir.mkdir()
        (blk_dir / "themes").write_text("not a dir", encoding="utf-8")
        self.assertEqual(self.run_sh(CLAUDE_THEME_SH, ["light"], extra_env={"CLAUDE_CONFIG_DIR": str(blk_dir)}).returncode, 1)

        # $HOME/.claude fallback when directory exists
        home_claude = self.iso.home / ".claude"
        home_claude.mkdir()
        self.assertEqual(self.run_sh(CLAUDE_THEME_SH, ["dark"], extra_env={"CLAUDE_CONFIG_DIR": None}).returncode, 0)
        self.assertEqual(json.loads((home_claude / "settings.json").read_text(encoding="utf-8")), {"theme": "custom:terminal"})


if __name__ == "__main__":
    unittest.main()
