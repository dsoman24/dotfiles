"""Tests for alacritty/.local/bin/theme (state/fallback, atomic writes, toggle, tmux dispatch)."""

from __future__ import annotations

import os
import stat
import unittest

from tests.alacritty.helpers import REAL_THEMES_DIR, AlacrittyHarness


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
        self.assertEqual(list(self.config_dir.glob(".theme.toml.*")), [])
        self.assertEqual(list(self.state_file.parent.glob(".theme.*")), [])

    def test_toggle_cycles_and_rejects_unpaired_or_unsuffixed_themes(self) -> None:
        # Starts from default solarized-dark -> light -> dark.
        r1 = self.h.run_theme(["toggle"])
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(), "solarized-light")

        r2 = self.h.run_theme(["toggle"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(), "solarized-dark")

        # Theme without -light/-dark suffix can be selected, but toggle fails cleanly without mutation.
        (self.themes_dir / "monokai.toml").write_text("[colors.primary]\nbackground = '#272822'\n", encoding="utf-8")
        self.assertEqual(self.h.run_theme(["monokai"]).returncode, 0)
        before_toml = (self.config_dir / "theme.toml").read_bytes()

        r3 = self.h.run_theme(["toggle"])
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("can't toggle 'monokai'", r3.stderr)
        self.assertEqual((self.config_dir / "theme.toml").read_bytes(), before_toml)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(), "monokai")

        # Stale state referencing a -light theme whose -dark twin doesn't exist fails cleanly.
        self.state_file.write_text("ghost-light\n", encoding="utf-8")
        r4 = self.h.run_theme(["toggle"])
        self.assertNotEqual(r4.returncode, 0)
        self.assertIn("unknown theme 'ghost-dark'", r4.stderr)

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

    def test_tmux_dispatch_and_listener_failure_tolerance(self) -> None:
        # Running tmux server + valid theme_listeners.sh -> light & dark dispatched.
        _, listener_log = self.h.install_tmux_shim(set_rc=0, create_listener=True)
        assert listener_log is not None

        r_light = self.h.run_theme(["solarized-light"])
        self.assertEqual(r_light.returncode, 0, r_light.stderr)
        r_dark = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r_dark.returncode, 0, r_dark.stderr)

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

        # Listener exits non-zero -> theme command still exits 0.
        self.h.install_tmux_shim(set_rc=0, create_listener=True, listener_rc=42)
        r_fail_listener = self.h.run_theme(["solarized-light"])
        self.assertEqual(r_fail_listener.returncode, 0, r_fail_listener.stderr)

        # Empty @tmux_dir -> still exits 0 cleanly.
        self.h.install_tmux_shim(set_rc=0, tmux_dir=None, create_listener=False)
        r_no_dir = self.h.run_theme(["solarized-dark"])
        self.assertEqual(r_no_dir.returncode, 0, r_no_dir.stderr)

    def test_xdg_unset_and_spaced_paths(self) -> None:
        spaced_home = self.h.iso.root / "home with spaces"
        self.h.stage_themes(xdg_config_home=spaced_home / ".config")
        r = self.h.run_theme(
            ["solarized-light"],
            extra_env={
                "HOME": str(spaced_home),
                "XDG_CONFIG_HOME": None,
                "XDG_STATE_HOME": None,
            },
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            (spaced_home / ".local" / "state" / "theme").read_text(encoding="utf-8").strip(),
            "solarized-light",
        )
        self.assertTrue((spaced_home / ".config" / "alacritty" / "theme.toml").is_file())


if __name__ == "__main__":
    unittest.main()
