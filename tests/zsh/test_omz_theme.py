"""Tests for zsh/.config/zsh/omz.zsh and dsoman24.zsh-theme."""

from __future__ import annotations

import os
import unittest

from tests.common import ZSH_CONFIG_DIR
from tests.zsh.helpers import ZshHarness, requires_pty, requires_zsh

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

    def test_omz_empty_or_unset_zsh_falls_back_to_default(self) -> None:
        """Both unset and empty-string ZSH fall back to $HOME/.oh-my-zsh via :-."""
        zsh_cfg = self.h.stage_core()
        expected = str(self.h.iso.home / ".oh-my-zsh")
        for zsh_val in (None, ""):
            with self.subTest(ZSH=zsh_val):
                if self.h.omz_log.exists():
                    self.h.omz_log.unlink()
                proc = self.h.run(
                    f'ZSH_CONFIG="{zsh_cfg}"\n'
                    f'source "{zsh_cfg}/omz.zsh"\n'
                    'print -r -- "$ZSH"\n',
                    extra_env={"ZSH": zsh_val},
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.strip(), expected)
                self.assertEqual(self.h.read_omz_log()["ZSH"], expected)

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

    def test_omz_broken_symlink_and_unreadable_oh_my_zsh_degrade_cleanly(self) -> None:
        """Broken-symlink and unreadable (chmod 000) oh-my-zsh.sh are skipped cleanly."""
        zsh_cfg = self.h.stage_core(fake_omz=False)
        omz_dir = self.h.iso.home / ".oh-my-zsh"
        omz_dir.mkdir(parents=True, exist_ok=True)
        omz_sh = omz_dir / "oh-my-zsh.sh"

        # Broken symlink
        omz_sh.symlink_to(self.h.iso.root / "missing_omz.sh")
        proc_broken = self.h.run(
            f'ZSH_CONFIG="{zsh_cfg}"\n'
            f'source "{zsh_cfg}/omz.zsh"\n'
        )
        self.assertEqual(proc_broken.returncode, 0, proc_broken.stderr)
        self.assertEqual(proc_broken.stderr, "")
        self.assertEqual(self.h.read_omz_log(), {})

        # Unreadable regular file (-f true, -r false)
        omz_sh.unlink()
        if os.geteuid() == 0:
            self.skipTest("running as root ignores 0000 file permissions")
        self.h.install_fake_omz()
        omz_sh.chmod(0o000)
        self.addCleanup(lambda p=omz_sh: p.exists() and p.chmod(0o600))
        proc_unreadable = self.h.run(
            f'ZSH_CONFIG="{zsh_cfg}"\n'
            f'source "{zsh_cfg}/omz.zsh"\n'
        )
        self.assertEqual(proc_unreadable.returncode, 0, proc_unreadable.stderr)
        self.assertEqual(proc_unreadable.stderr, "")
        self.assertEqual(self.h.read_omz_log(), {})

    def test_repo_omz_custom_layout_invariants(self) -> None:
        """No top-level *.zsh in zsh/.config/zsh/omz/ (would be double-sourced by OMZ)."""
        omz_custom = ZSH_CONFIG_DIR / "omz"
        stray = sorted(p.name for p in omz_custom.glob("*.zsh"))
        self.assertEqual(stray, [], f"Top-level *.zsh in ZSH_CUSTOM would be auto-sourced by OMZ: {stray}")
        self.assertTrue(THEME_FILE.is_file(), f"Missing theme file: {THEME_FILE}")

    def test_theme_prompt_preserves_literal_async_git_and_dynamic_expansion(self) -> None:
        """PROMPT keeps literal $(git_prompt_info) & ${vi_mode_indicator}, ANSI colors, and git prefix/suffix."""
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
            'FAKE_GIT_BRANCH=""\n'
            'print -r -- "RENDER1_BEGIN"\n'
            'print -P -- "$PROMPT"\n'
            'print -r -- "RENDER1_END"\n'
            'vi_mode_indicator="%F{magenta}[V-L]%f"\n'
            'FAKE_GIT_BRANCH="feat"\n'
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
        line1 = lines[0]
        self.assertTrue(line1.startswith("[%*] "), line1)
        self.assertIn("%n", line1)
        self.assertIn("%~", line1)
        self.assertEqual(line1.count("%{"), line1.count("%}"), line1)
        self.assertEqual(line1.count("%{"), 4, line1)
        self.assertIn("$fg[cyan]", line1)
        self.assertIn("$fg[green]", line1)
        self.assertIn("$reset_color", line1)
        self.assertEqual(lines[1], "${vi_mode_indicator} $ ")

        # Git prefix/suffix carry actual ANSI SGR color escapes wrapped in %{...%}.
        prefix = out.split("PREFIX=", 1)[1].splitlines()[0]
        suffix = out.split("SUFFIX=", 1)[1].splitlines()[0]
        self.assertEqual(prefix, " %{\x1b[33m%}git:(")
        self.assertTrue(suffix.startswith(")%{\x1b["), repr(suffix))
        self.assertTrue(suffix.endswith("m%}"), repr(suffix))
        self.assertEqual(prefix.count("%{"), prefix.count("%}"), prefix)
        self.assertEqual(suffix.count("%{"), suffix.count("%}"), suffix)

        # Live expansion renders ANSI escapes from colors, git_prompt_info, and vi_mode_indicator.
        render1 = out.split("RENDER1_BEGIN\n", 1)[1].split("\nRENDER1_END", 1)[0]
        render2 = out.split("RENDER2_BEGIN\n", 1)[1].split("\nRENDER2_END", 1)[0]
        for rendered in (render1, render2):
            self.assertIn("\x1b[36m", rendered)  # cyan username
            self.assertIn("\x1b[32m", rendered)  # green cwd
            self.assertNotIn("%{", rendered)
            self.assertNotIn("%}", rendered)
        self.assertIn("[I]", render1)
        self.assertNotIn("git:(", render1)
        self.assertIn("[V-L]", render2)
        self.assertIn("\x1b[33mgit:(feat)", render2)

    @requires_pty
    def test_live_pty_omz_theme_with_vi_mode(self) -> None:
        """Live PTY smoke test combining omz.zsh (dsoman24.zsh-theme) with vi.zsh."""
        zsh_cfg = self.h.stage_core()
        zshrc = (
            f'ZSH_CONFIG="{zsh_cfg}"\n'
            'FAKE_GIT_BRANCH="main"\n'
            f'source "{zsh_cfg}/omz.zsh"\n'
            f'source "{zsh_cfg}/vi.zsh"\n'
            "unsetopt BEEP\n"
        )
        rc, chunks = self.h.run_pty_interactive(
            zshrc,
            [
                (b"hello", b"hello"),
                (b"\x1b", lambda b: b"[N]" in b and b"\x1b[2 q" in b),
                (b"v", b"[V]"),
                (b"\x1b", b"[N]"),
                (b"i", lambda b: b"[I]" in b and b"\x1b[6 q" in b),
                (b"\x03", b"[I]"),
                (b"exit 0\r", None),
            ],
            ready_marker=lambda b: b"[I]" in b and b"git:(main)" in b and b"\x1b[6 q" in b,
        )
        self.assertEqual(rc, 0)
        init_out, _typed, esc_n, vis_v, back_n, ins_i, _ctrlc, exit_out = chunks
        self.assertIn(b"git:(main)", init_out)
        self.assertIn(b"\x1b[36m", init_out)
        self.assertIn(b"\x1b[33m", init_out)
        self.assertIn(b"[I]", init_out)
        self.assertIn(b"\x1b[6 q", init_out)
        self.assertIn(b"[N]", esc_n)
        self.assertIn(b"\x1b[2 q", esc_n)
        self.assertIn(b"[V]", vis_v)
        self.assertIn(b"[N]", back_n)
        self.assertIn(b"[I]", ins_i)
        self.assertIn(b"\x1b[6 q", ins_i)
        self.assertIn(b"\x1b[2 q", exit_out)


if __name__ == "__main__":
    unittest.main()
