"""Tests for alacritty/.local/bin/theme (state/fallback, atomic writes, toggle, tmux dispatch)."""

from __future__ import annotations

import os
import shutil
import stat
import unittest

from tests.alacritty.helpers import REAL_THEMES_DIR, AlacrittyHarness
from tests.common import wait_for


class TestThemeScript(unittest.TestCase):
    def setUp(self) -> None:
        self.h = AlacrittyHarness()
        self.addCleanup(self.h.cleanup)
        self.themes_dir = self.h.stage_themes()
        self.config_dir = self.h.iso.config / "alacritty"
        self.state_file = self.h.iso.state / "theme"
        self.h.install_tmux_shim(set_rc=1)  # default: no running tmux server

    def test_current_precedence_state_fallback_and_default(self) -> None:
        # 1) Neither state nor theme.toml -> defaults to solarized-dark.
        r0 = self.h.run_theme()
        self.assertEqual(r0.returncode, 0, r0.stderr)
        self.assertEqual(r0.stdout.strip(), "solarized-dark")

        # 2) No state, but theme.toml matches solarized-light -> cmp -s fallback detects it.
        (self.config_dir / "theme.toml").write_bytes(
            (REAL_THEMES_DIR / "solarized-light.toml").read_bytes()
        )
        r1 = self.h.run_theme()
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r1.stdout.strip(), "solarized-light")

        # 3) Empty/whitespace state file still falls back to theme.toml.
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text("   \r\n", encoding="utf-8")
        r2 = self.h.run_theme()
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout.strip(), "solarized-light")

        # 4) State file with no trailing newline, padding, and CRLF wins over theme.toml.
        self.state_file.write_bytes(b"  solarized-dark\r")
        r3 = self.h.run_theme()
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(r3.stdout.strip(), "solarized-dark")

        # 5) Unrecognized theme.toml with missing state -> falls back to solarized-dark.
        self.state_file.unlink()
        (self.config_dir / "theme.toml").write_text("# custom unmatched\n", encoding="utf-8")
        r4 = self.h.run_theme()
        self.assertEqual(r4.returncode, 0, r4.stderr)
        self.assertEqual(r4.stdout.strip(), "solarized-dark")

    def test_current_ignores_directory_at_state_or_theme_toml(self) -> None:
        """Directories at $state or theme.toml do not break current() (A1)."""
        self.state_file.mkdir(parents=True)
        (self.config_dir / "theme.toml").mkdir()
        r = self.h.run_theme()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "solarized-dark")

    def test_current_unreadable_guards_dirty_themes_and_empty_themes(self) -> None:
        """current() handles unreadable $state/theme.toml, dirty themes/ entries, and empty themes/."""
        theme_toml = self.config_dir / "theme.toml"
        theme_toml.write_bytes((REAL_THEMES_DIR / "solarized-light.toml").read_bytes())

        # Dirty entries sorting before solarized-light.toml in the cmp -s loop (L43).
        (self.themes_dir / "00_bogus.toml").mkdir()
        (self.themes_dir / "00_broken.toml").symlink_to(self.h.iso.root / "missing.toml")
        secret_theme = self.themes_dir / "00_secret.toml"
        secret_theme.write_text("# unreadable\n", encoding="utf-8")

        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        if os.geteuid() != 0:
            secret_theme.chmod(0o000)
            self.addCleanup(lambda: secret_theme.chmod(0o644) if secret_theme.exists() else None)
            self.state_file.write_text("solarized-dark\n", encoding="utf-8")
            self.state_file.chmod(0o000)
            self.addCleanup(lambda: self.state_file.chmod(0o644) if self.state_file.exists() else None)

        # Unreadable $state (non-root) falls through to cmp -s loop, skipping dirty themes/ entries.
        r1 = self.h.run_theme()
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r1.stderr, "")
        self.assertEqual(r1.stdout.strip(), "solarized-light")

        # Unreadable theme.toml (non-root) falls back to solarized-dark instead of failing under set -e.
        if os.geteuid() != 0:
            theme_toml.chmod(0o000)
            self.addCleanup(lambda: theme_toml.chmod(0o644) if theme_toml.exists() else None)
            r2 = self.h.run_theme()
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertEqual(r2.stderr, "")
            self.assertEqual(r2.stdout.strip(), "solarized-dark")

        # Empty themes/ directory: current() falls back to solarized-dark and `theme list` is empty.
        empty_cfg = self.h.iso.root / "empty_themes_cfg"
        (empty_cfg / "alacritty" / "themes").mkdir(parents=True)
        (empty_cfg / "alacritty" / "theme.toml").write_text("# unmatched\n", encoding="utf-8")
        empty_state = self.h.iso.root / "empty_state"
        env_empty = {"XDG_CONFIG_HOME": str(empty_cfg), "XDG_STATE_HOME": str(empty_state)}

        r_cur_empty = self.h.run_theme(extra_env=env_empty)
        self.assertEqual(r_cur_empty.returncode, 0, r_cur_empty.stderr)
        self.assertEqual(r_cur_empty.stderr, "")
        self.assertEqual(r_cur_empty.stdout.strip(), "solarized-dark")

        r_list_empty = self.h.run_theme(["list"], extra_env=env_empty)
        self.assertEqual(r_list_empty.returncode, 0, r_list_empty.stderr)
        self.assertEqual(r_list_empty.stderr, "")
        self.assertEqual(r_list_empty.stdout, "")

    def test_list_filters_dirs_broken_links_non_toml_and_unreadable_files(self) -> None:
        """list() returns valid regular/symlinked *.toml only (A1)."""
        (self.themes_dir / "README.md").write_text("", encoding="utf-8")
        (self.themes_dir / "bogus.toml").mkdir()
        (self.themes_dir / "broken.toml").symlink_to(self.h.iso.root / "missing.toml")
        unreadable = self.themes_dir / "secret.toml"
        unreadable.write_text("# secret\n", encoding="utf-8")
        if os.geteuid() != 0:
            unreadable.chmod(0o000)
            self.addCleanup(lambda: unreadable.chmod(0o644) if unreadable.exists() else None)

        r = self.h.run_theme(["list"])
        self.assertEqual(r.returncode, 0, r.stderr)
        expected = ["solarized-dark", "solarized-light"]
        if os.geteuid() == 0:
            expected.insert(0, "secret")
        self.assertEqual(r.stdout.splitlines(), expected)

    def test_switch_writes_atomically_permissions_and_replaces_symlink_safely(self) -> None:
        # Place a symlink at theme.toml pointing to a sentinel file; atomic mv must NOT mutate sentinel.
        sentinel = self.h.iso.root / "sentinel.toml"
        sentinel.write_text("# ORIGINAL SENTINEL\n", encoding="utf-8")
        theme_toml = self.config_dir / "theme.toml"
        theme_toml.symlink_to(sentinel)

        # Remove state dir to verify atomic_write creates parent directories.
        if self.h.iso.state.exists():
            self.h.iso.state.rmdir()

        r = self.h.run_theme(["solarized-light"])
        self.assertEqual(r.returncode, 0, r.stderr)

        self.assertFalse(theme_toml.is_symlink())
        self.assertEqual(
            theme_toml.read_bytes(),
            (REAL_THEMES_DIR / "solarized-light.toml").read_bytes(),
        )
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "# ORIGINAL SENTINEL\n")
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), "solarized-light\n")

        # Permissions are 0644 and zero leftover temp files remain.
        self.assertEqual(stat.S_IMODE(theme_toml.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(self.state_file.stat().st_mode), 0o644)
        self.assertEqual(list(self.config_dir.glob(".theme*")), [])
        self.assertEqual(list(self.state_file.parent.glob(".theme*")), [])

        # Symlink at $state is also replaced atomically without mutating its sentinel target.
        state_sentinel = self.h.iso.root / "state_sentinel"
        state_sentinel.write_text("ORIGINAL_STATE_SENTINEL\n", encoding="utf-8")
        self.state_file.unlink()
        self.state_file.symlink_to(state_sentinel)

        r2 = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertFalse(self.state_file.is_symlink())
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), "solarized-dark\n")
        self.assertEqual(state_sentinel.read_text(encoding="utf-8"), "ORIGINAL_STATE_SENTINEL\n")
        self.assertEqual(stat.S_IMODE(self.state_file.stat().st_mode), 0o644)
        self.assertEqual(list(self.state_file.parent.glob(".theme*")), [])

    def test_atomic_copy_and_write_failures_preserve_state_and_clean_temp(self) -> None:
        """atomic_copy/atomic_write failure paths clean up .theme* temp files and skip tmux."""
        theme_toml = self.config_dir / "theme.toml"

        # 1) Directory at $config/theme.toml -> rejected before writing; state preserved, no tmux.
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text("solarized-dark\n", encoding="utf-8")
        theme_toml.mkdir()
        self.h.iso.clear_calls()

        r_dir_toml = self.h.run_theme(["solarized-light"])
        self.assertNotEqual(r_dir_toml.returncode, 0)
        self.assertTrue(theme_toml.is_dir())
        self.assertEqual(list(theme_toml.iterdir()), [])
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), "solarized-dark\n")
        self.assertEqual(list(self.config_dir.glob(".theme*")), [])
        self.assertEqual(list(self.state_file.parent.glob(".theme*")), [])
        self.assertEqual(self.h.iso.read_calls("tmux"), [])

        # 2) Directory at $state -> rejected cleanly; no leftover temp files (outside or inside), no tmux.
        theme_toml.rmdir()
        self.state_file.unlink()
        self.state_file.mkdir()
        self.h.iso.clear_calls()

        r_dir_state = self.h.run_theme(["solarized-light"])
        self.assertNotEqual(r_dir_state.returncode, 0)
        self.assertTrue(self.state_file.is_dir())
        self.assertEqual(list(self.state_file.iterdir()), [])
        self.assertEqual(list(self.config_dir.glob(".theme*")), [])
        self.assertEqual(list(self.state_file.parent.glob(".theme*")), [])
        self.assertEqual(self.h.iso.read_calls("tmux"), [])

        # Clean up directory at $state and stage a valid baseline for post-mktemp and read-only tests.
        self.state_file.rmdir()
        self.assertEqual(self.h.run_theme(["solarized-dark"]).returncode, 0)
        dark_bytes = theme_toml.read_bytes()

        # 3) Failing `mv` after mktemp+cp+chmod exercises rm -f "$_tmp" cleanup in both atomic_copy & atomic_write.
        mv_shim = self.h.iso.add_script_shim("mv", "#!/bin/sh\nexit 1\n")
        self.addCleanup(lambda: mv_shim.unlink() if mv_shim.exists() else None)
        self.h.iso.clear_calls()
        r_mv_copy = self.h.run_theme(["solarized-light"])
        self.assertNotEqual(r_mv_copy.returncode, 0)
        self.assertEqual(theme_toml.read_bytes(), dark_bytes)
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), "solarized-dark\n")
        self.assertEqual(list(self.config_dir.glob(".theme*")), [])
        self.assertEqual(list(self.state_file.parent.glob(".theme*")), [])
        self.assertEqual(self.h.iso.read_calls("tmux"), [])

        # Fail `mv` only on $state (second mv) to cover atomic_write cleanup path (L87-89).
        real_mv = shutil.which("mv") or "/bin/mv"
        mv_shim.write_text(
            "#!/bin/sh\n"
            'for arg in "$@"; do last=$arg; done\n'
            f'if [ "$last" = "{self.state_file}" ]; then exit 1; fi\n'
            f'exec "{real_mv}" "$@"\n',
            encoding="utf-8",
        )
        mv_shim.chmod(0o755)
        self.h.iso.clear_calls()
        r_mv_write = self.h.run_theme(["solarized-light"])
        mv_shim.unlink()
        self.assertNotEqual(r_mv_write.returncode, 0)
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), "solarized-dark\n")
        self.assertEqual(list(self.config_dir.glob(".theme*")), [])
        self.assertEqual(list(self.state_file.parent.glob(".theme*")), [])
        self.assertEqual(self.h.iso.read_calls("tmux"), [])

        # Restore dark baseline before read-only tests.
        self.assertEqual(self.h.run_theme(["solarized-dark"]).returncode, 0)
        dark_bytes = theme_toml.read_bytes()

        if os.geteuid() != 0:
            # 4) Read-only $config dir -> atomic_copy mktemp fails; theme.toml & state untouched, no tmux.
            self.config_dir.chmod(0o555)
            self.addCleanup(lambda: self.config_dir.chmod(0o755) if self.config_dir.exists() else None)
            self.h.iso.clear_calls()

            r_ro_cfg = self.h.run_theme(["solarized-light"])
            self.config_dir.chmod(0o755)
            self.assertNotEqual(r_ro_cfg.returncode, 0)
            self.assertEqual(theme_toml.read_bytes(), dark_bytes)
            self.assertEqual(self.state_file.read_text(encoding="utf-8"), "solarized-dark\n")
            self.assertEqual(list(self.config_dir.glob(".theme*")), [])
            self.assertEqual(list(self.state_file.parent.glob(".theme*")), [])
            self.assertEqual(self.h.iso.read_calls("tmux"), [])

            # 5) Read-only $state parent dir -> atomic_write mktemp fails; state preserved, no tmux.
            self.state_file.parent.chmod(0o555)
            self.addCleanup(
                lambda: self.state_file.parent.chmod(0o755) if self.state_file.parent.exists() else None
            )
            self.h.iso.clear_calls()

            r_ro_state = self.h.run_theme(["solarized-light"])
            self.state_file.parent.chmod(0o755)
            self.assertNotEqual(r_ro_state.returncode, 0)
            self.assertEqual(self.state_file.read_text(encoding="utf-8"), "solarized-dark\n")
            self.assertEqual(list(self.config_dir.glob(".theme*")), [])
            self.assertEqual(list(self.state_file.parent.glob(".theme*")), [])
            self.assertEqual(self.h.iso.read_calls("tmux"), [])

    def test_toggle_cycles_and_rejects_unpaired_or_unsuffixed_themes(self) -> None:
        theme_toml = self.config_dir / "theme.toml"

        # Starts from default solarized-dark -> light -> dark.
        r1 = self.h.run_theme(["toggle"])
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(), "solarized-light")

        r2 = self.h.run_theme(["toggle"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(), "solarized-dark")

        # Toggle starting from cmp -s fallback (no $state, theme.toml matches solarized-light).
        self.state_file.unlink()
        theme_toml.write_bytes((REAL_THEMES_DIR / "solarized-light.toml").read_bytes())
        r_fallback = self.h.run_theme(["toggle"])
        self.assertEqual(r_fallback.returncode, 0, r_fallback.stderr)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(), "solarized-dark")
        self.assertEqual(theme_toml.read_bytes(), (REAL_THEMES_DIR / "solarized-dark.toml").read_bytes())

        # Custom pair (gruvbox-dark <-> gruvbox-light) toggles cleanly in both directions.
        gruv_dark = b"[colors.primary]\nbackground = '#282828'\n"
        gruv_light = b"[colors.primary]\nbackground = '#fbf1c7'\n"
        (self.themes_dir / "gruvbox-dark.toml").write_bytes(gruv_dark)
        (self.themes_dir / "gruvbox-light.toml").write_bytes(gruv_light)
        self.assertEqual(self.h.run_theme(["gruvbox-dark"]).returncode, 0)
        self.assertEqual(self.h.run_theme(["toggle"]).returncode, 0)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(), "gruvbox-light")
        self.assertEqual(theme_toml.read_bytes(), gruv_light)
        self.assertEqual(self.h.run_theme(["toggle"]).returncode, 0)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(), "gruvbox-dark")
        self.assertEqual(theme_toml.read_bytes(), gruv_dark)

        # Theme without -light/-dark suffix can be selected, but toggle fails cleanly without mutation.
        (self.themes_dir / "monokai.toml").write_text("[colors.primary]\nbackground = '#272822'\n", encoding="utf-8")
        self.assertEqual(self.h.run_theme(["monokai"]).returncode, 0)
        before_toml = theme_toml.read_bytes()

        r3 = self.h.run_theme(["toggle"])
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("can't toggle 'monokai'", r3.stderr)
        self.assertEqual(theme_toml.read_bytes(), before_toml)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(), "monokai")

        # Stale state referencing a -light or -dark theme whose twin doesn't exist fails cleanly.
        for stale, missing in (("ghost-light", "ghost-dark"), ("ghost-dark", "ghost-light")):
            with self.subTest(stale=stale):
                self.state_file.write_text(f"{stale}\n", encoding="utf-8")
                self.h.iso.clear_calls()
                r_pair = self.h.run_theme(["toggle"])
                self.assertNotEqual(r_pair.returncode, 0)
                self.assertIn(f"unknown theme '{missing}'", r_pair.stderr)
                self.assertEqual(theme_toml.read_bytes(), before_toml)
                self.assertEqual(self.h.iso.read_calls("tmux"), [])

        # Path-traversal $state is rejected after suffix swap without touching files or tmux.
        self.state_file.write_text("../evil-dark\n", encoding="utf-8")
        self.h.iso.clear_calls()
        r_trav = self.h.run_theme(["toggle"])
        self.assertNotEqual(r_trav.returncode, 0)
        self.assertIn("invalid theme name '../evil-light'", r_trav.stderr)
        self.assertEqual(theme_toml.read_bytes(), before_toml)
        self.assertEqual(self.h.iso.read_calls("tmux"), [])

    def test_validation_and_error_cases(self) -> None:
        # >1 argument.
        r_many = self.h.run_theme(["solarized-dark", "extra"])
        self.assertNotEqual(r_many.returncode, 0)
        self.assertIn("at most one argument", r_many.stderr)

        # Path traversal and dot names.
        for bad in ("../alacritty", "sub/theme", ".", ".."):
            with self.subTest(bad=bad):
                r = self.h.run_theme([bad])
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("invalid theme name", r.stderr)

        # Unknown theme prints available list.
        r_unk = self.h.run_theme(["nonexistent"])
        self.assertNotEqual(r_unk.returncode, 0)
        self.assertIn("unknown theme 'nonexistent'", r_unk.stderr)
        self.assertIn("solarized-dark, solarized-light", r_unk.stderr)

        # Missing themes directory fails for all subcommands.
        missing_cfg = self.h.iso.root / "no_themes_cfg"
        for argv in ([], ["list"], ["toggle"], ["solarized-dark"]):
            with self.subTest(missing_themes_argv=argv):
                r = self.h.run_theme(argv, extra_env={"XDG_CONFIG_HOME": str(missing_cfg)})
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("run theme on the machine running Alacritty", r.stderr)

        # Empty themes directory still handles unknown-theme error cleanly.
        empty_cfg = self.h.iso.root / "empty_themes_cfg"
        (empty_cfg / "alacritty" / "themes").mkdir(parents=True)
        r_empty = self.h.run_theme(["foo"], extra_env={"XDG_CONFIG_HOME": str(empty_cfg)})
        self.assertNotEqual(r_empty.returncode, 0)
        self.assertIn("unknown theme 'foo'", r_empty.stderr)

    def test_rejects_unreadable_directory_and_broken_symlink_theme_targets(self) -> None:
        """theme <name> rejects unreadable, dir, and broken-symlink targets without mutating state or tmux."""
        self.assertEqual(self.h.run_theme(["solarized-light"]).returncode, 0)
        theme_toml = self.config_dir / "theme.toml"
        before_bytes = theme_toml.read_bytes()

        (self.themes_dir / "bogus.toml").mkdir()
        (self.themes_dir / "broken.toml").symlink_to(self.h.iso.root / "missing.toml")
        targets = ["bogus", "broken"]
        if os.geteuid() != 0:
            secret = self.themes_dir / "secret.toml"
            secret.write_text("[colors.primary]\nbackground = '#000000'\n", encoding="utf-8")
            secret.chmod(0o000)
            self.addCleanup(lambda: secret.chmod(0o644) if secret.exists() else None)
            targets.append("secret")

        for name in targets:
            with self.subTest(target=name):
                self.h.iso.clear_calls()
                r = self.h.run_theme([name])
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(f"unknown theme '{name}'", r.stderr)
                self.assertEqual(theme_toml.read_bytes(), before_bytes)
                self.assertEqual(self.state_file.read_text(encoding="utf-8"), "solarized-light\n")
                self.assertEqual(self.h.iso.read_calls("tmux"), [])

    def test_tmux_dispatch_and_listener_failure_tolerance(self) -> None:
        # Running tmux server + valid theme_listeners.sh -> light & dark dispatched.
        _, listener_log = self.h.install_tmux_shim(set_rc=0, create_listener=True)
        assert listener_log is not None

        r_light = self.h.run_theme(["solarized-light"])
        self.assertEqual(r_light.returncode, 0, r_light.stderr)
        self.assertEqual(r_light.stderr, "")
        r_dark = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r_dark.returncode, 0, r_dark.stderr)
        self.assertEqual(r_dark.stderr, "")

        tmux_calls = self.h.iso.read_calls("tmux")
        self.assertEqual(
            [c["argv"] for c in tmux_calls],
            [
                ["set", "-s", "theme", "light"],
                ["show", "-gv", "@tmux_dir"],
                ["set", "-s", "theme", "dark"],
                ["show", "-gv", "@tmux_dir"],
            ],
        )
        self.assertEqual(listener_log.read_text(encoding="utf-8").splitlines(), ["light", "dark"])

        # Non-hyphenated *light theme (e.g. daylight) dispatches light to tmux & listener,
        # while toggle remains strict on *-dark/*-light twins; lightmode dispatches dark.
        (self.themes_dir / "daylight.toml").write_text("[colors.primary]\nbackground = '#ffffff'\n", encoding="utf-8")
        (self.themes_dir / "lightmode.toml").write_text("[colors.primary]\nbackground = '#111111'\n", encoding="utf-8")
        self.h.iso.clear_calls()
        listener_log.unlink()

        r_daylight = self.h.run_theme(["daylight"])
        self.assertEqual(r_daylight.returncode, 0, r_daylight.stderr)
        self.assertEqual(r_daylight.stderr, "")
        r_lightmode = self.h.run_theme(["lightmode"])
        self.assertEqual(r_lightmode.returncode, 0, r_lightmode.stderr)
        self.assertEqual(r_lightmode.stderr, "")
        self.assertEqual(
            [c["argv"] for c in self.h.iso.read_calls("tmux")],
            [
                ["set", "-s", "theme", "light"],
                ["show", "-gv", "@tmux_dir"],
                ["set", "-s", "theme", "dark"],
                ["show", "-gv", "@tmux_dir"],
            ],
        )
        self.assertEqual(listener_log.read_text(encoding="utf-8").splitlines(), ["light", "dark"])

        self.assertEqual(self.h.run_theme(["daylight"]).returncode, 0)
        r_daylight_toggle = self.h.run_theme(["toggle"])
        self.assertNotEqual(r_daylight_toggle.returncode, 0)
        self.assertIn("can't toggle 'daylight'", r_daylight_toggle.stderr)

        # set_rc=1 short-circuits: skips `tmux show` and listener, suppresses stderr.
        self.h.iso.clear_calls()
        listener_log.unlink()
        self.h.install_tmux_shim(
            set_rc=1,
            set_stderr="no server running on /tmp/tmux\n",
            create_listener=True,
        )
        r_set_fail = self.h.run_theme(["solarized-light"])
        self.assertEqual(r_set_fail.returncode, 0, r_set_fail.stderr)
        self.assertEqual(r_set_fail.stderr, "")
        self.assertEqual(
            [c["argv"] for c in self.h.iso.read_calls("tmux")],
            [["set", "-s", "theme", "light"]],
        )
        self.assertFalse(listener_log.exists())

        # show_rc=1 tolerated by `|| true` with empty stderr.
        self.h.iso.clear_calls()
        self.h.install_tmux_shim(
            set_rc=0,
            show_rc=1,
            show_stderr="invalid option: @tmux_dir\n",
            tmux_dir=None,
            create_listener=False,
        )
        r_show_fail = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r_show_fail.returncode, 0, r_show_fail.stderr)
        self.assertEqual(r_show_fail.stderr, "")
        self.assertEqual(
            [c["argv"] for c in self.h.iso.read_calls("tmux")],
            [["set", "-s", "theme", "dark"], ["show", "-gv", "@tmux_dir"]],
        )

        # Non-empty @tmux_dir with missing / unreadable / directory theme_listeners.sh tolerated cleanly.
        missing_listener_dir = self.h.iso.root / "tmux_missing_listener"
        missing_listener_dir.mkdir()
        self.h.install_tmux_shim(set_rc=0, tmux_dir=missing_listener_dir, create_listener=False)
        r_missing_listener = self.h.run_theme(["solarized-light"])
        self.assertEqual(r_missing_listener.returncode, 0, r_missing_listener.stderr)
        self.assertEqual(r_missing_listener.stderr, "")

        dir_listener_root = self.h.iso.root / "tmux_dir_listener"
        (dir_listener_root / "scripts" / "theme_listeners.sh").mkdir(parents=True)
        self.h.install_tmux_shim(set_rc=0, tmux_dir=dir_listener_root, create_listener=False)
        r_dir_listener = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r_dir_listener.returncode, 0, r_dir_listener.stderr)
        self.assertEqual(r_dir_listener.stderr, "")

        if os.geteuid() != 0:
            unreadable_dir = self.h.iso.root / "tmux_unreadable_listener"
            scripts_dir = unreadable_dir / "scripts"
            scripts_dir.mkdir(parents=True)
            unreadable_listener = scripts_dir / "theme_listeners.sh"
            unreadable_listener.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
            unreadable_listener.chmod(0o000)
            self.addCleanup(
                lambda: unreadable_listener.chmod(0o644) if unreadable_listener.exists() else None
            )
            self.h.install_tmux_shim(set_rc=0, tmux_dir=unreadable_dir, create_listener=False)
            r_unreadable_listener = self.h.run_theme(["solarized-light"])
            self.assertEqual(r_unreadable_listener.returncode, 0, r_unreadable_listener.stderr)
            self.assertEqual(r_unreadable_listener.stderr, "")

        # Spaced @tmux_dir + noisy listener stderr (both rc=0 and non-zero rc) suppressed cleanly.
        spaced_tmux_dir = self.h.iso.root / "tmux dir with spaces"
        _, spaced_log = self.h.install_tmux_shim(
            set_rc=0,
            tmux_dir=spaced_tmux_dir,
            create_listener=True,
            listener_rc=0,
            listener_stderr="listener warning on stderr\n",
        )
        assert spaced_log is not None
        if spaced_log.exists():
            spaced_log.unlink()
        r_spaced = self.h.run_theme(["solarized-light"])
        self.assertEqual(r_spaced.returncode, 0, r_spaced.stderr)
        self.assertEqual(r_spaced.stderr, "")
        self.assertEqual(spaced_log.read_text(encoding="utf-8").splitlines(), ["light"])

        self.h.install_tmux_shim(
            set_rc=0,
            tmux_dir=spaced_tmux_dir,
            create_listener=True,
            listener_rc=42,
            listener_stderr="listener failed loudly\n",
        )
        r_fail_listener = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r_fail_listener.returncode, 0, r_fail_listener.stderr)
        self.assertEqual(r_fail_listener.stderr, "")
        self.assertEqual(spaced_log.read_text(encoding="utf-8").splitlines(), ["light", "dark"])

        # Empty @tmux_dir -> still exits 0 cleanly.
        self.h.install_tmux_shim(set_rc=0, tmux_dir=None, create_listener=False)
        r_no_dir = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r_no_dir.returncode, 0, r_no_dir.stderr)
        self.assertEqual(r_no_dir.stderr, "")

    def test_dock_path_homebrew_append_and_missing_tmux_tolerance(self) -> None:
        """Dock PATH gets :/opt/homebrew/bin:/usr/local/bin appended; missing tmux (rc=127) is tolerated."""
        self.h.install_tmux_shim(set_rc=0, create_listener=True, log_env=["PATH"])
        dock_path = f"{self.h.iso.bin_dir}:/usr/bin:/bin"
        r_dock = self.h.run_theme(["solarized-light"], path=dock_path)
        self.assertEqual(r_dock.returncode, 0, r_dock.stderr)
        self.assertEqual(r_dock.stderr, "")
        calls = self.h.iso.read_calls("tmux")
        self.assertGreaterEqual(len(calls), 1)
        self.assertEqual(
            calls[0]["env"]["PATH"],
            f"{dock_path}:/opt/homebrew/bin:/usr/local/bin",
        )

        # Missing-tmux exit code 127 is tolerated with empty stderr and short-circuits dispatch.
        _, listener_log = self.h.install_tmux_shim(
            set_rc=127,
            set_stderr="sh: tmux: command not found\n",
            create_listener=True,
        )
        assert listener_log is not None
        if listener_log.exists():
            listener_log.unlink()
        self.h.iso.clear_calls()
        r_127 = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r_127.returncode, 0, r_127.stderr)
        self.assertEqual(r_127.stderr, "")
        self.assertEqual(
            [c["argv"] for c in self.h.iso.read_calls("tmux")],
            [["set", "-s", "theme", "dark"]],
        )
        self.assertFalse(listener_log.exists())
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), "solarized-dark\n")

        # Also verify running with no tmux binary on caller PATH (isolated TMUX_TMPDIR) exits 0 cleanly.
        no_tmux_path = self.h.iso.make_restricted_path(
            exclude=["tmux"],
            extra_tools=["cmp", "cp", "paste"],
            prepend_shims=False,
        )
        r_no_tmux = self.h.run_theme(["solarized-light"], path=no_tmux_path)
        self.assertEqual(r_no_tmux.returncode, 0, r_no_tmux.stderr)
        self.assertEqual(r_no_tmux.stderr, "")
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), "solarized-light\n")

    def test_xdg_unset_empty_and_spaced_paths(self) -> None:
        for label, xdg_val in (("unset", None), ("empty", "")):
            with self.subTest(xdg=label):
                spaced_home = self.h.iso.root / f"home with spaces {label}"
                self.h.stage_themes(xdg_config_home=spaced_home / ".config")
                r = self.h.run_theme(
                    ["solarized-light"],
                    extra_env={
                        "HOME": str(spaced_home),
                        "XDG_CONFIG_HOME": xdg_val,
                        "XDG_STATE_HOME": xdg_val,
                    },
                )
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(
                    (spaced_home / ".local" / "state" / "theme").read_text(encoding="utf-8").strip(),
                    "solarized-light",
                )
                self.assertTrue((spaced_home / ".config" / "alacritty" / "theme.toml").is_file())

    def test_macos_system_appearance_async_dispatch_and_guards(self) -> None:
        """On Darwin, theme switches macOS dark mode via detached osascript; skipped on non-Darwin/errors."""
        real_sleep = shutil.which("sleep") or "/bin/sleep"
        self.h.iso.add_script_shim("uname", "#!/bin/sh\necho Darwin\n")

        # 1. Light & dark dispatch exact osascript arguments, even when osascript fails loudly.
        self.h.iso.add_dispatcher(
            "osascript",
            default={"stdout": "noisy stdout\n", "stderr": "Not authorized\n", "rc": 1},
        )
        r_light = self.h.run_theme(["solarized-light"])
        self.assertEqual(r_light.returncode, 0, r_light.stderr)
        self.assertEqual(r_light.stdout, "")
        self.assertEqual(r_light.stderr, "")
        self.assertTrue(wait_for(lambda: len(self.h.iso.read_calls("osascript")) >= 1, timeout=3.0))

        r_dark = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r_dark.returncode, 0, r_dark.stderr)
        self.assertEqual(r_dark.stdout, "")
        self.assertEqual(r_dark.stderr, "")
        self.assertTrue(wait_for(lambda: len(self.h.iso.read_calls("osascript")) >= 2, timeout=3.0))

        self.assertEqual(
            [c["argv"] for c in self.h.iso.read_calls("osascript")],
            [
                ["-e", 'tell application "System Events" to tell appearance preferences to set dark mode to false'],
                ["-e", 'tell application "System Events" to tell appearance preferences to set dark mode to true'],
            ],
        )

        # 2. Read-only commands and invalid theme targets never invoke osascript.
        self.h.iso.clear_calls()
        self.assertEqual(self.h.run_theme().returncode, 0)
        self.assertEqual(self.h.run_theme(["list"]).returncode, 0)
        self.assertNotEqual(self.h.run_theme(["nonexistent"]).returncode, 0)
        self.assertEqual(self.h.iso.read_calls("osascript"), [])

        # 3. Detached / non-blocking: theme returns immediately while osascript is still blocked on a gate.
        gate = self.h.iso.root / "osa.gate"
        started = self.h.iso.root / "osa.started"
        done = self.h.iso.root / "osa.done"
        self.h.iso.add_script_shim(
            "osascript",
            f"""#!/bin/sh
touch "{started}"
i=0
while [ "$i" -lt 300 ] && [ ! -e "{gate}" ]; do
  "{real_sleep}" 0.01
  i=$((i + 1))
done
printf '%s\\n' "$2" > "{done}"
""",
        )
        r_async = self.h.run_theme(["solarized-light"])
        self.assertEqual(r_async.returncode, 0, r_async.stderr)
        self.assertFalse(done.exists(), "theme must not block waiting for osascript")
        self.assertTrue(wait_for(started.exists, timeout=3.0))
        gate.touch()
        self.assertTrue(wait_for(done.exists, timeout=3.0))
        self.assertEqual(
            done.read_text(encoding="utf-8").strip(),
            'tell application "System Events" to tell appearance preferences to set dark mode to false',
        )

        # 4. Non-Darwin OS skips osascript completely.
        self.h.iso.clear_calls()
        self.h.iso.add_script_shim("uname", "#!/bin/sh\necho Linux\n")
        self.h.iso.add_dispatcher("osascript", default={"stdout": "", "rc": 0})
        r_linux = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r_linux.returncode, 0, r_linux.stderr)
        self.assertEqual(self.h.iso.read_calls("osascript"), [])


if __name__ == "__main__":
    unittest.main()
