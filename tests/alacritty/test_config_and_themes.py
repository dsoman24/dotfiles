"""Schema, palette, keybinding, and cross-package tests for alacritty TOML configs."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import unittest

from tests.alacritty.helpers import (
    ALACRITTY_TOML,
    LINKS_BIN,
    REAL_THEMES_DIR,
    THEME_BIN,
    AlacrittyHarness,
    requires_tomllib,
    tomllib,
)
from tests.common import ZSH_CONFIG_DIR


class TestAlacrittyConfigAndThemes(unittest.TestCase):
    def test_scripts_are_executable_posix_sh(self) -> None:
        for script in (THEME_BIN, LINKS_BIN):
            with self.subTest(script=script.name):
                mode = script.stat().st_mode
                self.assertTrue(mode & stat.S_IXUSR, f"{script} is not user-executable")
                first_line = script.read_text(encoding="utf-8").splitlines()[0]
                self.assertEqual(first_line, "#!/bin/sh")

    @requires_tomllib
    def test_alacritty_toml_schema_imports_hints_window_font_and_binding(self) -> None:
        assert tomllib is not None
        cfg = tomllib.loads(ALACRITTY_TOML.read_text(encoding="utf-8"))

        # Exact import order; never import themes/ directly (bindings would stack).
        imports = cfg["general"]["import"]
        self.assertEqual(
            imports,
            [
                "~/.config/alacritty/theme.toml",
                "~/.config/alacritty/links.toml",
                "~/.config/alacritty/local.toml",
            ],
        )
        for entry in imports:
            self.assertNotIn("/themes/", entry)

        # Built-in URL & OSC 8 hyperlink hint restated with Cmd+click and Ctrl+Shift+O.
        hints = cfg["hints"]["enabled"]
        self.assertEqual(len(hints), 1)
        url_hint = hints[0]
        self.assertTrue(url_hint["hyperlinks"])
        self.assertTrue(url_hint["post_processing"])
        self.assertEqual(url_hint["command"], "/usr/bin/open")
        self.assertEqual(url_hint["mouse"], {"enabled": True, "mods": "Command"})
        self.assertEqual(url_hint["binding"], {"key": "O", "mods": "Control|Shift"})
        self.assertIn("https://", url_hint["regex"])

        # Window & font settings.
        self.assertEqual(cfg["window"]["option_as_alt"], "OnlyLeft")
        self.assertTrue(cfg["window"]["dynamic_padding"])
        self.assertEqual(cfg["window"]["decorations"], "Buttonless")
        self.assertEqual(cfg["window"]["padding"], {"x": 6, "y": 6})
        self.assertEqual(cfg["font"]["normal"]["family"], "MesloLGS Nerd Font Mono")
        self.assertEqual(cfg["font"]["size"], 12.0)

        # Cmd+Shift+T toggles theme via explicit $HOME/.local/bin/theme path.
        bindings = cfg["keyboard"]["bindings"]
        self.assertEqual(len(bindings), 1)
        b = bindings[0]
        self.assertEqual(b["key"], "T")
        self.assertEqual(b["mods"], "Command|Shift")
        self.assertEqual(b["command"]["program"], "/bin/sh")
        self.assertEqual(b["command"]["args"][0], "-c")
        self.assertIn("$HOME/.local/bin/theme", b["command"]["args"][1])
        self.assertIn("toggle", b["command"]["args"][1])

    @requires_tomllib
    def test_theme_files_pairs_dsr997_reports_and_solarized_palette_parity(self) -> None:
        assert tomllib is not None
        theme_files = sorted(REAL_THEMES_DIR.glob("*.toml"))
        self.assertGreaterEqual(len(theme_files), 2)

        parsed = {p.stem: tomllib.loads(p.read_text(encoding="utf-8")) for p in theme_files}
        names = set(parsed.keys())

        # Every -dark theme has a matching -light twin (and vice versa) with opposite DSR 997 report.
        for name, data in parsed.items():
            with self.subTest(theme=name):
                self.assertIn("colors", data)
                for section in ("primary", "cursor", "normal", "bright"):
                    self.assertIn(section, data["colors"])
                bindings = data["keyboard"]["bindings"]
                self.assertEqual(len(bindings), 1)
                b = bindings[0]
                self.assertEqual(b["key"], "T")
                self.assertEqual(b["mods"], "Command|Shift")
                if name.endswith("-dark"):
                    self.assertIn(name[:-5] + "-light", names)
                    # Dark theme reports "now light" (DSR 997;2) when toggled.
                    self.assertEqual(b["chars"], "\x1b[?997;2n")
                elif name.endswith("-light"):
                    self.assertIn(name[:-6] + "-dark", names)
                    # Light theme reports "now dark" (DSR 997;1) when toggled.
                    self.assertEqual(b["chars"], "\x1b[?997;1n")

        # Solarized dark & light share the exact same 16 ANSI colors; only primary/cursor differ.
        dark = parsed["solarized-dark"]["colors"]
        light = parsed["solarized-light"]["colors"]
        self.assertEqual(dark["normal"], light["normal"])
        self.assertEqual(dark["bright"], light["bright"])
        self.assertNotEqual(dark["primary"], light["primary"])
        self.assertNotEqual(dark["cursor"], light["cursor"])

    @requires_tomllib
    def test_alacritty_cmd_shift_t_binding_executes_under_bare_dock_path_and_spaced_home(self) -> None:
        """Execute the exact parsed Cmd+Shift+T binding command with bare Dock PATH & spaced HOME."""
        assert tomllib is not None
        cfg = tomllib.loads(ALACRITTY_TOML.read_text(encoding="utf-8"))
        cmd_cfg = cfg["keyboard"]["bindings"][0]["command"]

        with AlacrittyHarness() as h:
            spaced_home = h.iso.root / "User Home"
            bin_dir = spaced_home / ".local" / "bin"
            bin_dir.mkdir(parents=True)
            (bin_dir / "theme").symlink_to(THEME_BIN)
            h.stage_themes(xdg_config_home=spaced_home / ".config")
            # Install failing tmux shim ahead of bare system PATH so it never hits live tmux.
            h.install_tmux_shim(set_rc=1)
            dock_path = f"{h.iso.bin_dir}:/usr/bin:/bin"

            env = h.iso.base_env(
                {
                    "HOME": str(spaced_home),
                    "XDG_CONFIG_HOME": None,
                    "XDG_STATE_HOME": None,
                },
                path=dock_path,
            )
            # First press: default solarized-dark -> solarized-light.
            r1 = subprocess.run(
                [cmd_cfg["program"], *cmd_cfg["args"]],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            state_file = spaced_home / ".local" / "state" / "theme"
            self.assertEqual(state_file.read_text(encoding="utf-8").strip(), "solarized-light")

            # Second press: solarized-light -> solarized-dark.
            r2 = subprocess.run(
                [cmd_cfg["program"], *cmd_cfg["args"]],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertEqual(state_file.read_text(encoding="utf-8").strip(), "solarized-dark")

    def test_theme_list_matches_zsh_theme_completion_stems(self) -> None:
        """Cross-package parity: `theme list` and zsh `_theme` completion see identical theme names."""
        zsh = shutil.which("zsh")
        if not zsh:
            self.skipTest("zsh not installed")

        with AlacrittyHarness() as h:
            themes_dir = h.stage_themes()
            # Add invalid entries that BOTH theme list (A1) and zsh _theme must exclude.
            (themes_dir / "not_a_theme.txt").write_text("", encoding="utf-8")
            (themes_dir / "bogus.toml").mkdir()
            (themes_dir / "broken.toml").symlink_to(h.iso.root / "missing.toml")

            r_theme = h.run_theme(["list"])
            self.assertEqual(r_theme.returncode, 0, r_theme.stderr)
            listed = sorted(r_theme.stdout.splitlines())

            r_zsh = subprocess.run(
                [
                    zsh,
                    "-f",
                    "-c",
                    f'source "{ZSH_CONFIG_DIR / "theme.zsh"}"\n'
                    'compadd() { print -rl -- "$@"; }\n'
                    "CURRENT=2; _theme\n",
                ],
                env=h.iso.base_env(),
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_zsh.returncode, 0, r_zsh.stderr)
            zsh_candidates = r_zsh.stdout.splitlines()
            self.assertEqual(zsh_candidates[:3], ["--", "toggle", "list"])
            self.assertEqual(sorted(zsh_candidates[3:]), listed)


if __name__ == "__main__":
    unittest.main()
