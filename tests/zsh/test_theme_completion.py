"""Tests for zsh/.config/zsh/theme.zsh completion and compdef registration."""

from __future__ import annotations

import os
import unittest

from tests.common import ZSH_CONFIG_DIR
from tests.zsh.helpers import ZshHarness, requires_pty, requires_zsh

THEME_ZSH = ZSH_CONFIG_DIR / "theme.zsh"


@requires_zsh
class TestThemeCompletion(unittest.TestCase):
    def setUp(self) -> None:
        self.h = ZshHarness()
        self.addCleanup(self.h.cleanup)

    def test_completes_toggle_list_and_valid_toml_stems_at_arg1(self) -> None:
        """At CURRENT==2, completes toggle, list, real *.toml & Stow symlinks; excludes dirs/broken/non-toml (Z2)."""
        themes_dir = self.h.iso.config / "alacritty" / "themes"
        themes_dir.mkdir(parents=True)
        (themes_dir / "solarized-dark.toml").write_text("", encoding="utf-8")
        real_theme = self.h.iso.root / "stowed_light.toml"
        real_theme.write_text("", encoding="utf-8")
        (themes_dir / "solarized-light.toml").symlink_to(real_theme)
        (themes_dir / "README.md").write_text("", encoding="utf-8")
        (themes_dir / "bogus.toml").mkdir()
        (themes_dir / "broken.toml").symlink_to(self.h.iso.root / "missing.toml")

        proc = self.h.run(
            f'source "{THEME_ZSH}"\n'
            'compadd() { print -rl -- "$@"; }\n'
            'CURRENT=2\n'
            '_theme\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            proc.stdout.splitlines(),
            ["--", "toggle", "list", "solarized-dark", "solarized-light"],
        )

    def test_does_not_complete_for_non_second_position(self) -> None:
        themes_dir = self.h.iso.config / "alacritty" / "themes"
        themes_dir.mkdir(parents=True)
        (themes_dir / "solarized-dark.toml").write_text("", encoding="utf-8")

        for pos in (1, 3, 4):
            with self.subTest(CURRENT=pos):
                proc = self.h.run(
                    f'source "{THEME_ZSH}"\n'
                    'compadd() { print -r -- "CALLED:$*"; }\n'
                    f'CURRENT={pos}\n'
                    '_theme\n'
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout, "")

    def test_missing_or_empty_themes_dir_still_completes_toggle_and_list(self) -> None:
        # Missing directory:
        proc = self.h.run(
            f'source "{THEME_ZSH}"\n'
            'compadd() { print -rl -- "$@"; }\n'
            'CURRENT=2; _theme\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), ["--", "toggle", "list"])

        # Empty directory:
        (self.h.iso.config / "alacritty" / "themes").mkdir(parents=True)
        proc2 = self.h.run(
            f'source "{THEME_ZSH}"\n'
            'compadd() { print -rl -- "$@"; }\n'
            'CURRENT=2; _theme\n'
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(proc2.stdout.splitlines(), ["--", "toggle", "list"])

    def test_xdg_config_home_with_spaces_and_default_home_fallback(self) -> None:
        """Quoted $themes handles spaces under SH_WORD_SPLIT (Z2), and unset XDG falls back to ~/.config."""
        spaced_cfg = self.h.iso.root / "cfg with spaces"
        (spaced_cfg / "alacritty" / "themes").mkdir(parents=True)
        (spaced_cfg / "alacritty" / "themes" / "gruvbox-dark.toml").write_text("", encoding="utf-8")

        proc = self.h.run(
            'setopt SH_WORD_SPLIT\n'
            f'source "{THEME_ZSH}"\n'
            'compadd() { print -rl -- "$@"; }\n'
            'CURRENT=2; _theme\n',
            extra_env={"XDG_CONFIG_HOME": str(spaced_cfg)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), ["--", "toggle", "list", "gruvbox-dark"])

        # Unset or empty-string XDG_CONFIG_HOME falls back to $HOME/.config/alacritty/themes.
        home_themes = self.h.iso.home / ".config" / "alacritty" / "themes"
        home_themes.mkdir(parents=True)
        (home_themes / "nord-light.toml").write_text("", encoding="utf-8")
        for xdg_val in (None, ""):
            with self.subTest(XDG_CONFIG_HOME=xdg_val):
                proc2 = self.h.run(
                    f'source "{THEME_ZSH}"\n'
                    'compadd() { print -rl -- "$@"; }\n'
                    'CURRENT=2; _theme\n',
                    extra_env={"XDG_CONFIG_HOME": xdg_val},
                )
                self.assertEqual(proc2.returncode, 0, proc2.stderr)
                self.assertEqual(proc2.stdout.splitlines(), ["--", "toggle", "list", "nord-light"])

    def test_unreadable_toml_excluded(self) -> None:
        """Unreadable *.toml files (and symlinks to them) are excluded by (N-.r:t:r)."""
        if os.geteuid() == 0:
            self.skipTest("running as root ignores 0000 file permissions")
        themes_dir = self.h.iso.config / "alacritty" / "themes"
        themes_dir.mkdir(parents=True)
        (themes_dir / "solarized-dark.toml").write_text("", encoding="utf-8")
        secret = themes_dir / "secret.toml"
        secret.write_text("", encoding="utf-8")
        secret.chmod(0o000)
        self.addCleanup(lambda p=secret: p.exists() and p.chmod(0o600))
        (themes_dir / "secret-link.toml").symlink_to(secret)

        proc = self.h.run(
            f'source "{THEME_ZSH}"\n'
            'compadd() { print -rl -- "$@"; }\n'
            'CURRENT=2; _theme\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), ["--", "toggle", "list", "solarized-dark"])

    def test_stow_folded_themes_dir_and_special_filenames(self) -> None:
        """Stow-folded symlinked themes dir plus leading-hyphen and spaced theme names work."""
        stowed_themes = self.h.iso.root / "stowed_themes"
        stowed_themes.mkdir()
        (stowed_themes / "solarized-dark.toml").write_text("", encoding="utf-8")
        (stowed_themes / "-custom.toml").write_text("", encoding="utf-8")
        (stowed_themes / "my theme.toml").write_text("", encoding="utf-8")

        (self.h.iso.config / "alacritty").mkdir(parents=True)
        (self.h.iso.config / "alacritty" / "themes").symlink_to(stowed_themes)

        proc = self.h.run(
            'setopt SH_WORD_SPLIT\n'
            f'source "{THEME_ZSH}"\n'
            'compadd() { print -rl -- "$@"; }\n'
            'CURRENT=2; _theme\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        candidates = proc.stdout.splitlines()
        self.assertEqual(candidates[:3], ["--", "toggle", "list"])
        self.assertEqual(sorted(candidates[3:]), ["-custom", "my theme", "solarized-dark"])

    def test_compdef_absent_exits_zero_and_present_registers(self) -> None:
        """Sourcing theme.zsh without compdef exits 0 (Z1); with compdef registers _theme."""
        proc_no_compdef = self.h.run(
            f'source "{THEME_ZSH}"\n'
            'rc=$?\n'
            'print -r -- "RC=$rc FN=$+functions[_theme]"\n'
        )
        self.assertEqual(proc_no_compdef.returncode, 0, proc_no_compdef.stderr)
        self.assertEqual(proc_no_compdef.stdout.strip(), "RC=0 FN=1")

        # Real zsh compinit registration check.
        zcompdump = self.h.iso.cache / "zcompdump"
        proc_compinit = self.h.run(
            f'autoload -Uz compinit && compinit -C -d "{zcompdump}"\n'
            f'source "{THEME_ZSH}"\n'
            'print -r -- "COMP=${_comps[theme]:-MISSING}"\n'
        )
        self.assertEqual(proc_compinit.returncode, 0, proc_compinit.stderr)
        self.assertEqual(proc_compinit.stdout.strip(), "COMP=_theme")

    @requires_pty
    def test_live_pty_compinit_tab_completion(self) -> None:
        """Real compinit + Tab completion via ZLE completes toggle, theme stems, and leading-dash stems."""
        themes_dir = self.h.iso.config / "alacritty" / "themes"
        themes_dir.mkdir(parents=True)
        (themes_dir / "solarized-dark.toml").write_text("", encoding="utf-8")
        (themes_dir / "-custom.toml").write_text("", encoding="utf-8")
        zcompdump = self.h.iso.cache / "zcompdump"
        out_log = self.h.iso.root / "completed_themes.txt"

        zshrc = (
            "setopt PROMPT_SUBST\n"
            f'autoload -Uz compinit && compinit -C -d "{zcompdump}"\n'
            f'source "{THEME_ZSH}"\n'
            "unsetopt BEEP\n"
            f'theme() {{ print -r -- "$1" >> "{out_log}"; }}\n'
            "_n=0\n"
            "precmd() { (( _n++ )); }\n"
            "PROMPT='C${_n}>'\n"
        )
        rc, _chunks = self.h.run_pty_interactive(
            zshrc,
            [
                (b"theme tog\t", b"toggle"),
                (b"\r", b"C2>"),
                (b"theme sol\t", b"solarized-dark"),
                (b"\r", b"C3>"),
                (b"theme -cu\t", b"-custom"),
                (b"\r", b"C4>"),
                (b"exit 0\r", None),
            ],
            ready_marker=b"C1>",
        )
        self.assertEqual(rc, 0)
        self.assertEqual(
            out_log.read_text(encoding="utf-8").splitlines(),
            ["toggle", "solarized-dark", "-custom"],
        )


if __name__ == "__main__":
    unittest.main()
