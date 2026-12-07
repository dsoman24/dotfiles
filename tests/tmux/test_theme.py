"""Unit tests for theme_ping.sh, theme_listeners.sh, theme_osc11.sh, and agent theme hooks."""

from __future__ import annotations

import json
import os
import shutil
import time
import unittest
from pathlib import Path

from tests.common import IsolatedEnv, TMUX_DIR, TMUX_SCRIPTS_DIR, wait_for
from tests.tmux.helpers import reap_pids_from_file

THEME_PING_SH = TMUX_SCRIPTS_DIR / "theme_ping.sh"
THEME_LISTENERS_SH = TMUX_SCRIPTS_DIR / "theme_listeners.sh"
THEME_OSC11_SH = TMUX_SCRIPTS_DIR / "theme_osc11.sh"
AGY_THEME_SH = TMUX_DIR / "agents" / "agy_theme.sh"
CLAUDE_THEME_SH = TMUX_DIR / "agents" / "claude_theme.sh"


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
printf '%s|%s|%s\\n' "$(basename "$0")" "$1" "$TMUX_CONF_DIR" >> "{out_file}"
""",
            encoding="utf-8",
        )
        path.chmod(0o755)
        return path

    def test_theme_ping_valid_invalid_unset_xdg_and_failures(self) -> None:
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

        # Valid light & dark write atomic tmux-theme (0644) and forward exact mode to listeners
        for idx, mode in enumerate(("light", "dark"), 1):
            r = self.iso.run_bash(THEME_PING_SH, [mode])
            self.assertEqual(r.returncode, 0, r.stderr)
            state_file = self.iso.state / "tmux-theme"
            self.assertEqual(state_file.read_text(encoding="utf-8"), f"{mode}\n")
            self.assertEqual(state_file.stat().st_mode & 0o777, 0o644)
            self.assertTrue(wait_for(lambda n=idx: log.exists() and len(log.read_text().splitlines()) >= n, timeout=3.0))
        self.assertEqual(
            log.read_text(encoding="utf-8").splitlines(),
            [f"l.sh|light|{TMUX_DIR}", f"l.sh|dark|{TMUX_DIR}"],
        )

        # Write failure exits 1, makes 0 tmux calls, and leaves listener log unappended
        self.iso.clear_calls()
        blocker = self.iso.root / "not_a_dir"
        blocker.write_text("x", encoding="utf-8")
        r_fail = self.iso.run_bash(THEME_PING_SH, ["light"], extra_env={"XDG_STATE_HOME": str(blocker)})
        self.assertEqual(r_fail.returncode, 1)
        self.assertEqual(self.iso.read_calls("tmux"), [])
        self.assertEqual(
            log.read_text(encoding="utf-8").splitlines(),
            [f"l.sh|light|{TMUX_DIR}", f"l.sh|dark|{TMUX_DIR}"],
        )

        # Unset XDG_STATE_HOME falls back to $HOME/.local/state/tmux-theme
        r_default = self.iso.run_bash(THEME_PING_SH, ["light"], extra_env={"XDG_STATE_HOME": None})
        self.assertEqual(r_default.returncode, 0, r_default.stderr)
        default_state = self.iso.home / ".local" / "state" / "tmux-theme"
        self.assertEqual(default_state.read_text(encoding="utf-8"), "light\n")
        self.assertEqual(default_state.stat().st_mode & 0o777, 0o644)
        self.assertTrue(wait_for(lambda: len(log.read_text().splitlines()) >= 3, timeout=3.0))
        self.assertEqual(log.read_text(encoding="utf-8").splitlines()[2], f"l.sh|light|{TMUX_DIR}")

        # Exit-code propagation when theme_listeners.sh fails (tmux-locks blocked by regular file)
        bad_state = self.iso.root / "state_bad_lock"
        bad_state.mkdir()
        (bad_state / "tmux-locks").write_text("blocker", encoding="utf-8")
        r_prop = self.iso.run_bash(THEME_PING_SH, ["dark"], extra_env={"XDG_STATE_HOME": str(bad_state)})
        self.assertEqual(r_prop.returncode, 1)
        # theme_ping wrote tmux-theme before invoking theme_listeners.sh, which exited 1
        self.assertEqual((bad_state / "tmux-theme").read_text(encoding="utf-8"), "dark\n")

    def test_theme_ping_client_tty_osc_requery_detached_retry_and_guards(self) -> None:
        real_sleep = shutil.which("sleep") or "/bin/sleep"
        osc_query = b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\"
        listener_log = self.iso.root / "tty_listener.log"
        listener = self._make_recording_listener(self.iso.root / "l.sh", listener_log)
        self._mock_tmux(listeners=str(listener))

        sleep_log = self.iso.root / "sleep.log"
        sleep_done = self.iso.root / "sleep.done"
        gate1 = self.iso.root / "gate1"
        gate2 = self.iso.root / "gate2"
        self.iso.add_script_shim(
            "sleep",
            f"""#!/usr/bin/env bash
echo $$ >> "{self.pid_file}"
echo "$1" >> "{sleep_log}"
if [[ $1 == 0.5 ]]; then
    gate="{gate1}"
else
    gate="{gate2}"
fi
for _ in $(seq 1 300); do [[ -e "$gate" ]] && break; "{real_sleep}" 0.01; done
echo "$1" >> "{sleep_done}"
""",
        )

        # 1. Writable client_tty: returns immediately (detached), waits 0.5s, writes OSC 10/11,
        # waits 1s retry, and writes OSC 10/11 again.
        fake_tty = self.iso.root / "fake_tty"
        fake_tty.write_bytes(b"")
        r = self.iso.run_bash(THEME_PING_SH, ["light", str(fake_tty)])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")
        self.assertEqual((self.iso.state / "tmux-theme").read_text(encoding="utf-8"), "light\n")
        self.assertTrue(wait_for(lambda: listener_log.exists() and len(listener_log.read_text().splitlines()) >= 1))
        self.assertEqual(listener_log.read_text(encoding="utf-8").splitlines(), [f"l.sh|light|{TMUX_DIR}"])

        # Detached subshell is blocked on first sleep (0.5) and has not written yet
        self.assertTrue(wait_for(lambda: sleep_log.exists() and sleep_log.read_text().splitlines() == ["0.5"]))
        self.assertEqual(fake_tty.read_bytes(), b"")

        # Release first sleep -> first OSC 10/11 query written, then retry sleep (1) starts
        gate1.touch()
        self.assertTrue(wait_for(lambda: fake_tty.read_bytes() == osc_query))
        self.assertTrue(wait_for(lambda: sleep_log.read_text().splitlines() == ["0.5", "1"]))
        self.assertEqual(fake_tty.read_bytes(), osc_query)

        # Release retry sleep -> second OSC 10/11 query written
        gate2.touch()
        self.assertTrue(wait_for(lambda: fake_tty.read_bytes() == osc_query * 2))
        self.assertTrue(wait_for(lambda: sleep_done.exists() and len(sleep_done.read_text().splitlines()) == 2))

        # 2a. Client tty disappears during initial sleep -> not recreated and retry skipped
        for p in (sleep_log, sleep_done, gate1, gate2):
            p.unlink()
        vanish1 = self.iso.root / "vanish1"
        vanish1.write_bytes(b"")
        r_v1 = self.iso.run_bash(THEME_PING_SH, ["dark", str(vanish1)])
        self.assertEqual(r_v1.returncode, 0, r_v1.stderr)
        self.assertTrue(wait_for(lambda: sleep_log.exists() and sleep_log.read_text().splitlines() == ["0.5"]))
        vanish1.unlink()
        gate1.touch()
        gate2.touch()
        self.assertTrue(wait_for(lambda: sleep_done.exists() and sleep_done.read_text().splitlines() == ["0.5"]))
        time.sleep(0.05)
        self.assertFalse(vanish1.exists())
        self.assertEqual(sleep_log.read_text(encoding="utf-8").splitlines(), ["0.5"])

        # 2b. Client tty disappears between initial write and retry -> not recreated
        for p in (sleep_log, sleep_done, gate1, gate2):
            p.unlink()
        vanish2 = self.iso.root / "vanish2"
        vanish2.write_bytes(b"")
        r_v2 = self.iso.run_bash(THEME_PING_SH, ["light", str(vanish2)])
        self.assertEqual(r_v2.returncode, 0, r_v2.stderr)
        self.assertTrue(wait_for(lambda: sleep_log.exists() and sleep_log.read_text().splitlines() == ["0.5"]))
        gate1.touch()
        self.assertTrue(wait_for(lambda: vanish2.read_bytes() == osc_query))
        self.assertTrue(wait_for(lambda: sleep_log.read_text().splitlines() == ["0.5", "1"]))
        vanish2.unlink()
        gate2.touch()
        self.assertTrue(wait_for(lambda: sleep_done.exists() and sleep_done.read_text().splitlines() == ["0.5", "1"]))
        time.sleep(0.05)
        self.assertFalse(vanish2.exists())

        # Swap to an instant recording sleep shim for guard, error, spaces, and exit-code checks
        self.iso.add_script_shim(
            "sleep",
            f"""#!/usr/bin/env bash
echo "$1" >> "{sleep_log}"
""",
        )

        # 3. Empty, missing, directory, and read-only client_tty -> exit 0, no subshell spawned
        missing_tty = self.iso.root / "no_such_tty"
        unwritable_cases: list[str] = ["", str(missing_tty), str(self.iso.root)]
        ro_tty: Path | None = None
        if os.geteuid() != 0:
            ro_tty = self.iso.root / "ro_tty"
            ro_tty.write_bytes(b"")
            ro_tty.chmod(0o444)
            self.addCleanup(lambda: ro_tty.chmod(0o644) if ro_tty and ro_tty.exists() else None)
            unwritable_cases.append(str(ro_tty))

        for tty_arg in unwritable_cases:
            with self.subTest(tty_arg=tty_arg):
                if sleep_log.exists():
                    sleep_log.unlink()
                r_skip = self.iso.run_bash(THEME_PING_SH, ["dark", tty_arg])
                self.assertEqual(r_skip.returncode, 0, r_skip.stderr)
                self.assertEqual(r_skip.stderr, "")
                self.assertFalse(sleep_log.exists(), f"should not spawn OSC subshell for {tty_arg!r}")
        self.assertFalse(missing_tty.exists())
        if ro_tty is not None:
            self.assertEqual(ro_tty.read_bytes(), b"")

        # 4. Invalid $1 and atomic-write failure with valid writable tty -> exit 1, zero writes, zero spawns
        valid_tty = self.iso.root / "valid_tty"
        valid_tty.write_bytes(b"")
        if sleep_log.exists():
            sleep_log.unlink()
        self.assertEqual(self.iso.run_bash(THEME_PING_SH, ["bogus", str(valid_tty)]).returncode, 1)
        self.assertFalse(sleep_log.exists())
        self.assertEqual(valid_tty.read_bytes(), b"")

        self.iso.clear_calls()
        blocker = self.iso.root / "state_blocker"
        blocker.write_text("x", encoding="utf-8")
        r_wfail = self.iso.run_bash(
            THEME_PING_SH,
            ["light", str(valid_tty)],
            extra_env={"XDG_STATE_HOME": str(blocker)},
        )
        self.assertEqual(r_wfail.returncode, 1)
        self.assertEqual(self.iso.read_calls("tmux"), [])
        self.assertFalse(sleep_log.exists())
        self.assertEqual(valid_tty.read_bytes(), b"")

        # 5. client_tty path containing spaces works safely
        spaced_tty = self.iso.root / "client tty (1)"
        spaced_tty.write_bytes(b"")
        r_space = self.iso.run_bash(THEME_PING_SH, ["dark", str(spaced_tty)])
        self.assertEqual(r_space.returncode, 0, r_space.stderr)
        self.assertTrue(wait_for(lambda: spaced_tty.read_bytes() == osc_query * 2))

        # 6. 2-arg call still propagates theme_listeners.sh exit code (1) on failure
        bad_state = self.iso.root / "state_bad_lock_2arg"
        bad_state.mkdir()
        (bad_state / "tmux-locks").write_text("blocker", encoding="utf-8")
        prop_tty = self.iso.root / "prop_tty"
        prop_tty.write_bytes(b"")
        r_prop2 = self.iso.run_bash(
            THEME_PING_SH,
            ["light", str(prop_tty)],
            extra_env={"XDG_STATE_HOME": str(bad_state)},
        )
        self.assertEqual(r_prop2.returncode, 1)
        self.assertEqual((bad_state / "tmux-theme").read_text(encoding="utf-8"), "light\n")
        self.assertTrue(wait_for(lambda: prop_tty.read_bytes() == osc_query * 2))

    def test_theme_ping_client_tty_real_sleep_detached_nonblocking(self) -> None:
        osc_query = b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\"
        self.iso.add_script_shim("tmux", "#!/bin/sh\nexit 0\n")
        real_tty = self.iso.root / "real_tty"
        real_tty.write_bytes(b"")

        t0 = time.monotonic()
        r = self.iso.run_bash(THEME_PING_SH, ["dark", str(real_tty)])
        elapsed = time.monotonic() - t0
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")
        # Detached background subshell must not block caller on the 0.5s + 1s sleeps
        self.assertLess(elapsed, 0.4, f"theme_ping.sh blocked for {elapsed:.3f}s")
        self.assertEqual(real_tty.read_bytes(), b"")
        # Wait for both the initial query (~0.5s) and retry (~1s later) before teardown
        self.assertTrue(wait_for(lambda: real_tty.read_bytes() == osc_query, timeout=2.0))
        self.assertTrue(wait_for(lambda: real_tty.read_bytes() == osc_query * 2, timeout=3.0))

    def test_theme_listeners_precedence_whitespace_and_error_paths(self) -> None:
        desired = self.iso.state / "tmux-locks" / "desired-theme"

        # 1. Explicit arg beats everything and skips tmux list-clients
        self._mock_tmux(clients="dark\n")
        (self.iso.state / "theme").write_text("solarized-dark\n", encoding="utf-8")
        r_exp = self.iso.run_bash(THEME_LISTENERS_SH, ["light"])
        self.assertEqual(r_exp.returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")
        self.assertFalse(any(c["argv"][0] == "list-clients" for c in self.iso.read_calls("tmux")))

        # Invalid explicit arg -> exit 1
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["invalid"]).returncode, 1)

        # 2. $state/theme WITHOUT trailing newline still resolves
        (self.iso.state / "theme").write_text("solarized-light", encoding="utf-8")
        self._mock_tmux(clients="dark\n")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")

        # 3. $state/theme matching *dark overrides client light
        (self.iso.state / "theme").write_text("solarized-dark\n", encoding="utf-8")
        self._mock_tmux(clients="light\n")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "dark")

        # 4. Trailing whitespace / CRLF in $state/theme resolves to light
        for raw in ("solarized-light \r\n", "  solarized-light\t\r", "solarized-light \t \n"):
            with self.subTest(raw=raw):
                (self.iso.state / "theme").write_text(raw, encoding="utf-8")
                self._mock_tmux(clients="dark\n")
                self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
                self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")

        # 5. Whitespace-only $state/theme falls through to client / tmux-theme instead of misclassifying as dark
        for ws in ("   \t\r\n", "   "):
            with self.subTest(ws=ws):
                (self.iso.state / "theme").write_text(ws, encoding="utf-8")
                (self.iso.state / "tmux-theme").write_text("dark\n", encoding="utf-8")
                self._mock_tmux(clients="light\n")
                self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
                self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")

                self._mock_tmux(clients="")
                (self.iso.state / "tmux-theme").write_text("light\n", encoding="utf-8")
                self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
                self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")

        # 6. Unknown non-empty $state/theme (non-*light) resolves to dark
        (self.iso.state / "theme").write_text("gruvbox\n", encoding="utf-8")
        self._mock_tmux(clients="light\n")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "dark")

        # 7. Unreadable $state/theme falls through (non-root)
        if os.geteuid() != 0:
            theme_file = self.iso.state / "theme"
            theme_file.write_text("solarized-light\n", encoding="utf-8")
            theme_file.chmod(0o000)
            self.addCleanup(lambda: theme_file.chmod(0o644) if theme_file.exists() else None)
            self._mock_tmux(clients="dark\n")
            self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
            self.assertEqual(desired.read_text(encoding="utf-8").strip(), "dark")
            theme_file.chmod(0o644)

        # 8. Missing/empty $state/theme -> first valid client_theme wins
        (self.iso.state / "theme").write_text("", encoding="utf-8")
        (self.iso.state / "tmux-theme").write_text("dark\n", encoding="utf-8")
        self._mock_tmux(clients="unknown\nlight\ndark\n")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")

        # 9. No valid client_theme -> $state/tmux-theme wins
        self._mock_tmux(clients="unknown\n")
        (self.iso.state / "tmux-theme").write_text("light", encoding="utf-8")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "light")

        # 10. Invalid $state/tmux-theme falls back to dark
        (self.iso.state / "theme").unlink()
        (self.iso.state / "tmux-theme").write_text("bogus\n", encoding="utf-8")
        self._mock_tmux(clients="")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "dark")

        # 11. Everything absent -> falls back to dark
        (self.iso.state / "tmux-theme").unlink()
        self._mock_tmux(clients="")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual(desired.read_text(encoding="utf-8").strip(), "dark")

        # 12. Unset XDG_STATE_HOME falls back to $HOME/.local/state
        home_state = self.iso.home / ".local" / "state"
        home_state.mkdir(parents=True, exist_ok=True)
        (home_state / "theme").write_text("solarized-light\n", encoding="utf-8")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, extra_env={"XDG_STATE_HOME": None}).returncode, 0)
        self.assertEqual((home_state / "tmux-locks" / "desired-theme").read_text(encoding="utf-8").strip(), "light")

        # 13. Lock/write failure (XDG_STATE_HOME=<regular file>) exits 1
        blocker = self.iso.root / "xdg_file"
        blocker.write_text("x", encoding="utf-8")
        self.assertEqual(
            self.iso.run_bash(THEME_LISTENERS_SH, ["light"], extra_env={"XDG_STATE_HOME": str(blocker)}).returncode,
            1,
        )

    def test_theme_listeners_discovery_dedup_env_and_noise_suppression(self) -> None:
        log = self.iso.root / "disc.log"
        ad1 = self.iso.root / "alpha.sh"
        ad1.write_text("", encoding="utf-8")
        th1 = self._make_recording_listener(self.iso.root / "alpha_theme.sh", log)

        # Adapter without _theme.sh -> ignored
        ad_no_th = self.iso.root / "plain.sh"
        ad_no_th.write_text("", encoding="utf-8")

        # Extra listener + noisy listener (stdout/stderr must be suppressed)
        extra = self._make_recording_listener(self.iso.root / "extra.sh", log)
        noisy_marker = self.iso.root / "noisy.done"
        noisy = self.iso.root / "noisy.sh"
        noisy.write_text(
            f"""#!/usr/bin/env bash
echo $$ >> "{self.pid_file}"
echo "NOISY_STDOUT"
echo "NOISY_STDERR" >&2
touch "{noisy_marker}"
""",
            encoding="utf-8",
        )
        noisy.chmod(0o755)

        extra_listeners = [str(th1), str(extra), str(extra), str(noisy)]
        if os.geteuid() != 0:
            unreadable = self._make_recording_listener(self.iso.root / "secret.sh", log)
            unreadable.chmod(0o000)
            self.addCleanup(lambda: unreadable.chmod(0o644) if unreadable.exists() else None)
            extra_listeners.append(str(unreadable))

        # Duplicate ad1 in @agent_adapters AND th1 repeated in @theme_listeners -> each runs ONLY ONCE!
        self._mock_tmux(
            adapters=f"{ad1} {ad1} {ad_no_th}",
            listeners=" ".join(extra_listeners),
        )
        res = self.iso.run_bash(THEME_LISTENERS_SH, ["light"])
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "")
        self.assertEqual(res.stderr, "")
        self.assertTrue(wait_for(noisy_marker.exists, timeout=3.0))
        self.assertTrue(wait_for(lambda: log.exists() and len(log.read_text().splitlines()) == 2, timeout=3.0))
        lines = sorted(log.read_text(encoding="utf-8").splitlines())
        self.assertEqual(
            lines,
            [
                f"alpha_theme.sh|light|{TMUX_DIR}",
                f"extra.sh|light|{TMUX_DIR}",
            ],
        )

    def test_theme_listeners_latest_wins_serialization_and_parallel_distinct(self) -> None:
        entered1 = self.iso.root / "entered1"
        release1 = self.iso.root / "release1"
        guard = self.iso.root / "active.guard"
        overlap = self.iso.root / "overlap.err"
        results = self.iso.root / "results.log"
        fast_log = self.iso.root / "fast.log"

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

        fast = self.iso.root / "fast_theme.sh"
        fast.write_text(
            f"""#!/usr/bin/env bash
echo $$ >> "{self.pid_file}"
echo "$1" >> "{fast_log}"
""",
            encoding="utf-8",
        )
        fast.chmod(0o755)

        self._mock_tmux(listeners=f"{gated} {fast}")
        # Call 1 acquires gated lock with light and pauses at gate (returns immediately because detached!)
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["light"]).returncode, 0)
        self.assertTrue(wait_for(entered1.exists, timeout=3.0))

        # Distinct fast listener MUST complete BEFORE gated's release1.touch() (parallel distinct!)
        self.assertTrue(wait_for(lambda: fast_log.exists() and len(fast_log.read_text().splitlines()) >= 1, timeout=3.0))
        self.assertEqual(fast_log.read_text(encoding="utf-8").splitlines(), ["light"])
        self.assertFalse(results.exists(), "gated listener should still be blocked on release1")

        # Rapid switches while Call 1 holds gated lock -> desired-theme ends up "dark"
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["dark"]).returncode, 0)
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["light"]).returncode, 0)
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["dark"]).returncode, 0)
        self.assertTrue(wait_for(lambda: len(fast_log.read_text().splitlines()) == 4, timeout=3.0))
        self.assertFalse(results.exists(), "gated listener should still be blocked before release1.touch()")

        release1.touch()
        self.assertTrue(wait_for(lambda: results.exists() and len(results.read_text().splitlines()) == 4, timeout=5.0))
        self.assertFalse(overlap.exists(), "Same listener overlapped!")
        runs = results.read_text(encoding="utf-8").splitlines()
        self.assertEqual(runs[0], "light")
        # Every queued waiter reads latest desired-theme ("dark") inside the lock
        self.assertEqual(runs[1:], ["dark", "dark", "dark"])

    def test_theme_listeners_corrupt_desired_theme_mid_lock_fallback(self) -> None:
        entered = self.iso.root / "corrupt_entered"
        release = self.iso.root / "corrupt_release"
        results = self.iso.root / "corrupt_results.log"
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

        # Call 1 holds lock with light
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["light"]).returncode, 0)
        self.assertTrue(wait_for(entered.exists, timeout=3.0))

        # Call 2 queues with fallback=dark, then corrupt desired-theme before Call 1 releases lock
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["dark"]).returncode, 0)
        desired = self.iso.state / "tmux-locks" / "desired-theme"
        desired.write_text("corrupted-value\n", encoding="utf-8")

        release.touch()
        self.assertTrue(wait_for(lambda: results.exists() and len(results.read_text().splitlines()) == 2, timeout=5.0))
        self.assertEqual(results.read_text(encoding="utf-8").splitlines(), ["light", "dark"])


class TestThemeOsc11(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_osc11_")
        self.addCleanup(self.iso.cleanup)
        self.no_proc = str(self.iso.root / "no_proc")

    def _run(self, args: list[str], extra_env: dict[str, str | None] | None = None):
        env: dict[str, str | None] = {"TMUX_PROC_ROOT": self.no_proc}
        if extra_env:
            env.update(extra_env)
        return self.iso.run_bash(THEME_OSC11_SH, args, extra_env=env)

    def test_validation_errors(self) -> None:
        ad = self.iso.root / "claude.sh"
        ad.write_text("", encoding="utf-8")

        self.iso.add_dispatcher("tmux", default={"stdout": "#fdf6e3\n", "rc": 0})
        bad_list: list[list[str]] = [
            [],
            ["blue", str(ad)],
            ["DARK", str(ad)],
            ["light", str(self.iso.root / "missing.sh")],
        ]
        if os.geteuid() != 0:
            unreadable = self.iso.root / "unreadable.sh"
            unreadable.write_text("", encoding="utf-8")
            unreadable.chmod(0o000)
            self.addCleanup(lambda: unreadable.chmod(0o644) if unreadable.exists() else None)
            bad_list.append(["light", str(unreadable)])

        for bad_args in bad_list:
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

    def test_osc11_empty_panes_zero_match_and_duplicate_tty_dedup(self) -> None:
        claude_ad = self.iso.root / "claude.sh"
        claude_ad.write_text("", encoding="utf-8")

        # 1. Empty list-panes -> 0 ps calls, 0 if-shell calls
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@theme_bg_light"], "stdout": "#fdf6e3\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "", "rc": 0},
            ],
        )
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        self.assertEqual(self._run(["light", str(claude_ad)]).returncode, 0)
        self.assertEqual(self.iso.read_calls("ps"), [])
        self.assertFalse(any(c["argv"][0] == "if-shell" for c in self.iso.read_calls("tmux")))

        # 2. Active panes with duplicate TTY + 0 matches -> 1 ps call with deduplicated TTYs, 0 if-shell calls
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@theme_bg_light"], "stdout": "#fdf6e3\n", "rc": 0},
                {
                    "prefix": ["list-panes"],
                    "stdout": "\n".join(
                        [
                            "%1 100 /dev/ttys001 0",
                            "%2 200 /dev/ttys001 0",
                            "%3 300 /dev/ttys002 0",
                        ]
                    )
                    + "\n",
                    "rc": 0,
                },
            ],
        )
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "\n".join(
                    [
                        "100 1 100 100 ttys001 -zsh",
                        "200 1 200 200 ttys001 -zsh",
                        "300 1 300 300 ttys002 -zsh",
                    ]
                )
                + "\n",
                "rc": 0,
            },
        )
        self.assertEqual(self._run(["light", str(claude_ad)]).returncode, 0)
        ps_calls = self.iso.read_calls("ps")
        self.assertEqual(len(ps_calls), 1)
        self.assertIn("ttys001,ttys002", ps_calls[0]["argv"])
        self.assertFalse(any(c["argv"][0] == "if-shell" for c in self.iso.read_calls("tmux")))

    def test_osc11_hex_encoding_copy_mode_guard_and_claude_builtin_fast_path(self) -> None:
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

        # 2. Mixed panes: %1 claude, %2 in_mode=1 skipped, %3 @anthropic-ai/claude-code/, %4 myclaude (no match), %5 claude/versions/2.1.0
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
                            "%5 500 /dev/ttys005 0",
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
                        "500 1 500 501 ttys005 -zsh",
                        "501 500 501 501 ttys005 /Users/me/.local/share/claude/versions/2.1.0 --resume",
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
        self.assertIn("ttys001,ttys003,ttys004,ttys005", ps_calls[0]["argv"])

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
                ";",
                "if-shell", "-t", "%5", "-F", "#{!:#{pane_in_mode}}", f"send-keys -t '%5' -H {expected_hex}",
            ],
        )

    def test_osc11_agy_builtin_fast_path(self) -> None:
        sentinel = self.iso.root / "agy_exec_sentinel"
        agy_ad = self.iso.root / "agy.sh"
        agy_ad.write_text(f"#!/usr/bin/env bash\ntouch '{sentinel}'\n", encoding="utf-8")
        agy_ad.chmod(0o755)

        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@theme_bg_dark"], "stdout": "#002b36\n", "rc": 0},
                {
                    "prefix": ["list-panes"],
                    "stdout": "\n".join(
                        [
                            "%1 100 /dev/ttys001 0",
                            "%2 200 /dev/ttys002 0",
                            "%3 300 /dev/ttys003 0",
                            "%4 400 /dev/ttys004 1",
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
                        "101 100 101 101 ttys001 agy --resume",
                        "200 1 200 201 ttys002 -zsh",
                        "201 200 201 201 ttys002 /opt/bin/agy",
                        "300 1 300 301 ttys003 -zsh",
                        "301 300 301 301 ttys003 myagy --resume",
                    ]
                )
                + "\n",
                "rc": 0,
            },
        )
        res = self._run(["dark", str(agy_ad)])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(sentinel.exists(), "agy.sh built-in fast path must not execute agy.sh")

        ps_calls = self.iso.read_calls("ps")
        self.assertEqual(len(ps_calls), 1)
        self.assertIn("ttys001,ttys002,ttys003", ps_calls[0]["argv"])

        expected_hex = " ".join(f"{b:02x}" for b in b"\x1b]11;rgb:0000/2b2b/3636\x1b\\")
        send_calls = [c for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "if-shell"]
        self.assertEqual(len(send_calls), 1)
        self.assertEqual(
            send_calls[0]["argv"],
            [
                "if-shell", "-t", "%1", "-F", "#{!:#{pane_in_mode}}", f"send-keys -t '%1' -H {expected_hex}",
                ";",
                "if-shell", "-t", "%2", "-F", "#{!:#{pane_in_mode}}", f"send-keys -t '%2' -H {expected_hex}",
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

        # Unset TMUX_CONF_DIR defaults to repo's tmux config dir
        env_log.unlink()
        res_default = self._run(["dark", str(custom)], extra_env={"TMUX_CONF_DIR": None})
        self.assertEqual(res_default.returncode, 0, res_default.stderr)
        logged_default = env_log.read_text(encoding="utf-8")
        self.assertIn(f"100|/dev/ttys001|50|{TMUX_DIR}|SNAP", logged_default)


class TestAgyThemeHook(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_agy_theme_")
        self.addCleanup(self.iso.cleanup)
        self.cfg_dir = self.iso.root / "agy_cfg"

    def _leftover_temps(self, directory: Path) -> list[Path]:
        return [p for p in directory.iterdir() if p.name.startswith(".settings.")]

    def test_invalid_args_missing_dir_and_missing_python3(self) -> None:
        # Invalid arguments exit 1
        for bad in ([], [""], ["LIGHT"], ["auto"], ["dark "]):
            with self.subTest(bad=bad):
                r = self.iso.run_bash(AGY_THEME_SH, bad, extra_env={"AGY_CONFIG_DIR": str(self.cfg_dir)})
                self.assertEqual(r.returncode, 1)

        # Missing config dir exits 0 silently without creating it
        r_missing = self.iso.run_bash(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r_missing.returncode, 0)
        self.assertEqual(r_missing.stdout, "")
        self.assertEqual(r_missing.stderr, "")
        self.assertFalse(self.cfg_dir.exists())

        # Missing python3 exits 1 when config dir exists
        self.cfg_dir.mkdir()
        no_py_path = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=False)
        r_nopy = self.iso.run_bash(
            AGY_THEME_SH,
            ["light"],
            extra_env={"AGY_CONFIG_DIR": str(self.cfg_dir)},
            path=no_py_path,
        )
        self.assertEqual(r_nopy.returncode, 1)
        self.assertFalse((self.cfg_dir / "settings.json").exists())

    def test_create_update_mode_preservation_and_idempotency(self) -> None:
        self.cfg_dir.mkdir()
        settings = self.cfg_dir / "settings.json"

        # Creates settings.json with "solarized light"
        r1 = self.iso.run_bash(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"colorScheme": "solarized light"})
        self.assertTrue(settings.read_text(encoding="utf-8").endswith("\n"))
        self.assertEqual(self._leftover_temps(self.cfg_dir), [])

        # Updates to "solarized dark" preserving other keys and custom mode 0o640
        settings.write_text(
            json.dumps({"other": 42, "nested": {"k": "v"}, "colorScheme": "solarized light"}) + "\n",
            encoding="utf-8",
        )
        settings.chmod(0o640)
        r2 = self.iso.run_bash(AGY_THEME_SH, ["dark"], extra_env={"AGY_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(
            json.loads(settings.read_text(encoding="utf-8")),
            {"other": 42, "nested": {"k": "v"}, "colorScheme": "solarized dark"},
        )
        self.assertEqual(settings.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self._leftover_temps(self.cfg_dir), [])

        # Idempotent repeat preserves inode and mtime
        os.utime(settings, (1_700_000_000, 1_700_000_000))
        st_before = settings.stat()
        r3 = self.iso.run_bash(AGY_THEME_SH, ["dark"], extra_env={"AGY_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r3.returncode, 0, r3.stderr)
        st_after = settings.stat()
        self.assertEqual(st_after.st_ino, st_before.st_ino)
        self.assertEqual(st_after.st_mtime_ns, st_before.st_mtime_ns)
        self.assertEqual(self._leftover_temps(self.cfg_dir), [])

    def test_malformed_array_unreadable_and_default_home_fallback(self) -> None:
        self.cfg_dir.mkdir()
        settings = self.cfg_dir / "settings.json"

        # Malformed JSON -> exits 1 untouched
        settings.write_text("{not valid json", encoding="utf-8")
        r_bad = self.iso.run_bash(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r_bad.returncode, 1)
        self.assertEqual(settings.read_text(encoding="utf-8"), "{not valid json")
        self.assertEqual(self._leftover_temps(self.cfg_dir), [])

        # JSON array (non-object) -> exits 1 untouched
        settings.write_text("[1, 2, 3]\n", encoding="utf-8")
        r_arr = self.iso.run_bash(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r_arr.returncode, 1)
        self.assertEqual(settings.read_text(encoding="utf-8"), "[1, 2, 3]\n")
        self.assertEqual(self._leftover_temps(self.cfg_dir), [])

        # Unreadable settings.json (chmod 000) -> exits 1 untouched (non-root)
        if os.geteuid() != 0:
            settings.write_text('{"colorScheme": "solarized dark"}\n', encoding="utf-8")
            settings.chmod(0o000)
            self.addCleanup(lambda: settings.chmod(0o644) if settings.exists() else None)
            r_perm = self.iso.run_bash(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": str(self.cfg_dir)})
            self.assertEqual(r_perm.returncode, 1)
            settings.chmod(0o644)
            self.assertEqual(settings.read_text(encoding="utf-8"), '{"colorScheme": "solarized dark"}\n')
            self.assertEqual(self._leftover_temps(self.cfg_dir), [])

        # Unset AGY_CONFIG_DIR falls back to $HOME/.gemini/antigravity-cli
        default_dir = self.iso.home / ".gemini" / "antigravity-cli"
        # Absent default dir -> exit 0 without creating it
        self.assertEqual(self.iso.run_bash(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": None}).returncode, 0)
        self.assertFalse(default_dir.exists())
        # Present default dir -> writes settings.json there
        default_dir.mkdir(parents=True)
        r_def = self.iso.run_bash(AGY_THEME_SH, ["light"], extra_env={"AGY_CONFIG_DIR": None})
        self.assertEqual(r_def.returncode, 0, r_def.stderr)
        self.assertEqual(
            json.loads((default_dir / "settings.json").read_text(encoding="utf-8")),
            {"colorScheme": "solarized light"},
        )


class TestClaudeThemeHook(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_claude_theme_")
        self.addCleanup(self.iso.cleanup)
        self.cfg_dir = self.iso.root / "claude_cfg"

    def _leftover_temps(self, directory: Path, prefix: str) -> list[Path]:
        return [p for p in directory.iterdir() if p.name.startswith(prefix)]

    def test_invalid_args_missing_dir_and_blocked_themes_path(self) -> None:
        for bad in ([], [""], ["DARK"], ["auto"], ["light "]):
            with self.subTest(bad=bad):
                r = self.iso.run_bash(CLAUDE_THEME_SH, bad, extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)})
                self.assertEqual(r.returncode, 1)

        # Missing $CLAUDE_CONFIG_DIR -> silent exit 0 without creating it
        r_missing = self.iso.run_bash(CLAUDE_THEME_SH, ["light"], extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r_missing.returncode, 0)
        self.assertFalse(self.cfg_dir.exists())

        # Blocked themes path (regular file at $CLAUDE_CONFIG_DIR/themes) -> exit 1
        self.cfg_dir.mkdir()
        (self.cfg_dir / "themes").write_text("not a dir", encoding="utf-8")
        r_blk = self.iso.run_bash(CLAUDE_THEME_SH, ["light"], extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r_blk.returncode, 1)

    def test_terminal_json_atomic_idempotency_and_missing_python3(self) -> None:
        self.cfg_dir.mkdir()
        themes_dir = self.cfg_dir / "themes"
        term_json = themes_dir / "terminal.json"

        # Missing python3 still writes terminal.json (0644) and exits 0 without creating settings.json
        no_py_path = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=False)
        r_nopy = self.iso.run_bash(
            CLAUDE_THEME_SH,
            ["light"],
            extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)},
            path=no_py_path,
        )
        self.assertEqual(r_nopy.returncode, 0, r_nopy.stderr)
        self.assertEqual(term_json.read_text(encoding="utf-8"), '{"name": "Terminal", "base": "light"}\n')
        self.assertEqual(term_json.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self._leftover_temps(themes_dir, ".terminal."), [])
        self.assertFalse((self.cfg_dir / "settings.json").exists())

        # Idempotent repeat preserves terminal.json inode and mtime
        os.utime(term_json, (1_700_000_000, 1_700_000_000))
        st_before = term_json.stat()
        r_idem = self.iso.run_bash(
            CLAUDE_THEME_SH,
            ["light"],
            extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)},
            path=no_py_path,
        )
        self.assertEqual(r_idem.returncode, 0, r_idem.stderr)
        st_after = term_json.stat()
        self.assertEqual(st_after.st_ino, st_before.st_ino)
        self.assertEqual(st_after.st_mtime_ns, st_before.st_mtime_ns)

        # Switching to dark updates terminal.json cleanly
        r_dark = self.iso.run_bash(
            CLAUDE_THEME_SH,
            ["dark"],
            extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)},
            path=no_py_path,
        )
        self.assertEqual(r_dark.returncode, 0, r_dark.stderr)
        self.assertEqual(term_json.read_text(encoding="utf-8"), '{"name": "Terminal", "base": "dark"}\n')
        self.assertEqual(term_json.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self._leftover_temps(themes_dir, ".terminal."), [])

    def test_settings_json_create_merge_preserve_existing_errors_and_home_fallback(self) -> None:
        self.cfg_dir.mkdir()
        settings = self.cfg_dir / "settings.json"
        term_json = self.cfg_dir / "themes" / "terminal.json"

        # 1. Creates settings.json with 0644 when absent
        r1 = self.iso.run_bash(CLAUDE_THEME_SH, ["light"], extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"theme": "custom:terminal"})
        self.assertEqual(settings.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self._leftover_temps(self.cfg_dir, ".settings."), [])

        # 2. Merges into existing settings.json without theme, preserving keys and custom mode 0600
        settings.write_text(json.dumps({"model": "opus", "nested": {"a": 1}}) + "\n", encoding="utf-8")
        settings.chmod(0o600)
        r2 = self.iso.run_bash(CLAUDE_THEME_SH, ["dark"], extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(
            json.loads(settings.read_text(encoding="utf-8")),
            {"model": "opus", "nested": {"a": 1}, "theme": "custom:terminal"},
        )
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self._leftover_temps(self.cfg_dir, ".settings."), [])

        # 3. Existing "theme": "dark" is NOT overwritten (inode/mtime preserved) while terminal.json updates
        settings.write_text(json.dumps({"theme": "dark", "keep": True}) + "\n", encoding="utf-8")
        os.utime(settings, (1_700_000_000, 1_700_000_000))
        st_before = settings.stat()
        r3 = self.iso.run_bash(CLAUDE_THEME_SH, ["light"], extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)})
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(term_json.read_text(encoding="utf-8"), '{"name": "Terminal", "base": "light"}\n')
        st_after = settings.stat()
        self.assertEqual(st_after.st_ino, st_before.st_ino)
        self.assertEqual(st_after.st_mtime_ns, st_before.st_mtime_ns)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"theme": "dark", "keep": True})

        # 4. Malformed JSON, JSON array, and unreadable settings.json all exit 0 untouched
        for label, content in (("malformed", "{bad json"), ("array", '["x"]\n')):
            with self.subTest(label=label):
                settings.write_text(content, encoding="utf-8")
                r = self.iso.run_bash(CLAUDE_THEME_SH, ["dark"], extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)})
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(settings.read_text(encoding="utf-8"), content)
                self.assertEqual(term_json.read_text(encoding="utf-8"), '{"name": "Terminal", "base": "dark"}\n')

        if os.geteuid() != 0:
            settings.write_text('{"keep": 1}\n', encoding="utf-8")
            settings.chmod(0o000)
            self.addCleanup(lambda: settings.chmod(0o644) if settings.exists() else None)
            r_unr = self.iso.run_bash(CLAUDE_THEME_SH, ["light"], extra_env={"CLAUDE_CONFIG_DIR": str(self.cfg_dir)})
            self.assertEqual(r_unr.returncode, 0, r_unr.stderr)
            settings.chmod(0o644)
            self.assertEqual(settings.read_text(encoding="utf-8"), '{"keep": 1}\n')
            self.assertEqual(term_json.read_text(encoding="utf-8"), '{"name": "Terminal", "base": "light"}\n')

        # 5. Unset CLAUDE_CONFIG_DIR falls back to $HOME/.claude
        home_claude = self.iso.home / ".claude"
        self.assertEqual(self.iso.run_bash(CLAUDE_THEME_SH, ["light"], extra_env={"CLAUDE_CONFIG_DIR": None}).returncode, 0)
        self.assertFalse(home_claude.exists())
        home_claude.mkdir()
        r_home = self.iso.run_bash(CLAUDE_THEME_SH, ["dark"], extra_env={"CLAUDE_CONFIG_DIR": None})
        self.assertEqual(r_home.returncode, 0, r_home.stderr)
        self.assertEqual(
            (home_claude / "themes" / "terminal.json").read_text(encoding="utf-8"),
            '{"name": "Terminal", "base": "dark"}\n',
        )
        self.assertEqual(
            json.loads((home_claude / "settings.json").read_text(encoding="utf-8")),
            {"theme": "custom:terminal"},
        )


if __name__ == "__main__":
    unittest.main()
