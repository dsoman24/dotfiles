"""Tests for zsh/.config/zsh/omz.zsh and dsoman24.zsh-theme."""

from __future__ import annotations

import unittest

from tests.common import ZSH_CONFIG_DIR
from tests.zsh.helpers import ZshHarness, requires_zsh

OMZ_ZSH = ZSH_CONFIG_DIR / "omz.zsh"
THEME_FILE = ZSH_CONFIG_DIR / "omz" / "themes" / "dsoman24.zsh-theme"


@requires_zsh
class TestOmzAndTheme(unittest.TestCase):
    def setUp(self) -> None:
        self.h = ZshHarness()
        self.addCleanup(self.h.cleanup)

    def test_omz_pre_source_config_and_export(self) -> None:
        zsh_cfg = self.h.stage_core()
        proc = self.h.run(
            f'ZSH_CONFIG="{zsh_cfg}"\n'
            f'source "{zsh_cfg}/omz.zsh"\n'
            '/bin/sh -c \'printf "EXPORTED_ZSH=%s\\n" "$ZSH"\'\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"EXPORTED_ZSH={self.h.iso.home / '.oh-my-zsh'}", proc.stdout)

        omz = self.h.read_omz_log()
        self.assertEqual(omz["ZSH"], str(self.h.iso.home / ".oh-my-zsh"))
        self.assertEqual(omz["ZSH_CUSTOM"], str(zsh_cfg / "omz"))
        self.assertEqual(omz["ZSH_THEME"], "dsoman24")
        self.assertEqual(omz["PLUGINS"], "git")
        self.assertEqual(omz["OMZ_UPDATE_MODE"], "reminder")

    def test_omz_preserves_preset_zsh_env_var(self) -> None:
        """Pre-set $ZSH (e.g. from ~/.zshenv) is respected instead of overwritten (Z5)."""
        custom_omz = self.h.iso.root / "custom_omz"
        zsh_cfg = self.h.stage_core(omz_dir=custom_omz)
        proc = self.h.run(
            f'ZSH_CONFIG="{zsh_cfg}"\n'
            f'source "{zsh_cfg}/omz.zsh"\n',
            extra_env={"ZSH": str(custom_omz)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        omz = self.h.read_omz_log()
        self.assertEqual(omz["ZSH"], str(custom_omz))

    def test_omz_standalone_fallback_without_zsh_config(self) -> None:
        """Sourcing omz.zsh standalone resolves ZSH_CUSTOM via ${0:h}/omz (Z5)."""
        zsh_cfg = self.h.stage_core()
        proc = self.h.run(
            'unset ZSH_CONFIG\n'
            f'source "{zsh_cfg}/omz.zsh"\n'
            'print -r -- "$ZSH_CUSTOM"\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), str(zsh_cfg / "omz"))
        self.assertEqual(self.h.read_omz_log()["ZSH_CUSTOM"], str(zsh_cfg / "omz"))

    def test_omz_missing_or_dir_oh_my_zsh_degrades_cleanly(self) -> None:
        """Missing oh-my-zsh.sh or a directory of that name exits 0 without errors (Z5)."""
        zsh_cfg = self.h.stage_core(fake_omz=False)
        proc = self.h.run(
            f'ZSH_CONFIG="{zsh_cfg}"\n'
            f'source "{zsh_cfg}/omz.zsh"\n'
            'zstyle -s ":omz:update" mode upd\n'
            'print -r -- "$ZSH_THEME|$upd"\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(proc.stdout.strip(), "dsoman24|reminder")

        # Also guard against a directory named oh-my-zsh.sh.
        (self.h.iso.home / ".oh-my-zsh" / "oh-my-zsh.sh").mkdir(parents=True)
        proc2 = self.h.run(
            f'ZSH_CONFIG="{zsh_cfg}"\n'
            f'source "{zsh_cfg}/omz.zsh"\n'
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(proc2.stderr, "")

    def test_repo_omz_custom_layout_invariants(self) -> None:
        """No top-level *.zsh in zsh/.config/zsh/omz/ (would be double-sourced by OMZ)."""
        omz_custom = ZSH_CONFIG_DIR / "omz"
        stray = sorted(p.name for p in omz_custom.glob("*.zsh"))
        self.assertEqual(stray, [], f"Top-level *.zsh in ZSH_CUSTOM would be auto-sourced by OMZ: {stray}")
        self.assertTrue(THEME_FILE.is_file(), f"Missing theme file: {THEME_FILE}")

    def test_theme_prompt_preserves_literal_async_git_and_dynamic_expansion(self) -> None:
        """PROMPT keeps literal $(git_prompt_info) & ${vi_mode_indicator} and renders dynamically."""
        zsh_cfg = self.h.stage_core()
        proc = self.h.run(
            f'ZSH_CONFIG="{zsh_cfg}"\n'
            f'source "{zsh_cfg}/omz.zsh"\n'
            'print -r -- "RAW_PROMPT_BEGIN"\n'
            'print -r -- "$PROMPT"\n'
            'print -r -- "RAW_PROMPT_END"\n'
            'print -r -- "PREFIX=$ZSH_THEME_GIT_PROMPT_PREFIX"\n'
            'print -r -- "SUFFIX=$ZSH_THEME_GIT_PROMPT_SUFFIX"\n'
            'vi_mode_indicator="%F{green}[I]%f"\n'
            'FAKE_GIT_PROMPT_INFO=""\n'
            'print -r -- "RENDER1_BEGIN"\n'
            'print -P -- "$PROMPT"\n'
            'print -r -- "RENDER1_END"\n'
            'vi_mode_indicator="%F{magenta}[V-L]%f"\n'
            'FAKE_GIT_PROMPT_INFO=" git:(feat)"\n'
            'print -r -- "RENDER2_BEGIN"\n'
            'print -P -- "$PROMPT"\n'
            'print -r -- "RENDER2_END"\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout

        raw_prompt = out.split("RAW_PROMPT_BEGIN\n", 1)[1].split("\nRAW_PROMPT_END", 1)[0]
        # Critical for modern OMZ lib/async_prompt.zsh detection:
        self.assertIn("$(git_prompt_info)", raw_prompt)
        self.assertIn("${vi_mode_indicator}", raw_prompt)
        lines = raw_prompt.splitlines()
        self.assertEqual(len(lines), 2, f"Expected 2-line PROMPT, got: {raw_prompt!r}")
        self.assertEqual(lines[1], "${vi_mode_indicator} $ ")

        # Git prefix/suffix strings present.
        self.assertIn("git:(", out.split("PREFIX=", 1)[1].splitlines()[0])
        self.assertIn(")", out.split("SUFFIX=", 1)[1].splitlines()[0])

        # Live expansion reflects dynamic changes to both vi_mode_indicator and git_prompt_info.
        render1 = out.split("RENDER1_BEGIN\n", 1)[1].split("\nRENDER1_END", 1)[0]
        render2 = out.split("RENDER2_BEGIN\n", 1)[1].split("\nRENDER2_END", 1)[0]
        self.assertIn("[I]", render1)
        self.assertNotIn("git:(feat)", render1)
        self.assertIn("[V-L]", render2)
        self.assertIn("git:(feat)", render2)


if __name__ == "__main__":
    unittest.main()
