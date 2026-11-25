"""Tests for zsh/.zshrc entry point, ordering, history/bell, layers, and local.zsh."""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest

from tests.common import REPO_ROOT
from tests.zsh.helpers import ZSH, ZshHarness, requires_zsh


@requires_zsh
class TestZshrc(unittest.TestCase):
    def setUp(self) -> None:
        self.h = ZshHarness()
        self.addCleanup(self.h.cleanup)

    def test_module_order_and_omz_overrides(self) -> None:
        """env -> omz -> vi -> theme -> history/bell -> layers -> local.zsh -> tmux."""
        local_bin = self.h.iso.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        trace = self.h.iso.root / "trace.log"

        self.h.stage_core(
            layers={
                "alpha": (
                    'print -r -- "layer:alpha" >> "$ZSH_TRACE_FILE"\n'
                    'LAYER_SEEN_KEYTIMEOUT=$KEYTIMEOUT\n'
                    'LAYER_SEEN_THEME_FN=$+functions[_theme]\n'
                    'LAYER_SEEN_HISTSIZE=$HISTSIZE\n'
                    'LAYER_SEEN_BEEP=${options[beep]}\n'
                    'LAYER_VAL=from_layer\n'
                ),
            },
            local_zsh='print -r -- "local" >> "$ZSH_TRACE_FILE"\nLOCAL_SEEN_LAYER=$LAYER_VAL\nLAYER_VAL=from_local\n',
        )

        proc = self.h.run(
            'source "$HOME/.zshrc"\n'
            'print -r -- "HISTSIZE=$HISTSIZE"\n'
            'print -r -- "SAVEHIST=$SAVEHIST"\n'
            'print -r -- "HIST_IGNORE_ALL_DUPS=${options[histignorealldups]}"\n'
            'print -r -- "BEEP=${options[beep]}"\n'
            'print -r -- "KEYMAP=$(bindkey -lL main)"\n'
            'print -r -- "COMPDEFS=${(j:,:)_FAKE_COMPDEF_CALLS}"\n'
            'print -r -- "LAYER_VAL=$LAYER_VAL"\n'
            'print -r -- "LOCAL_SEEN_LAYER=$LOCAL_SEEN_LAYER"\n'
            'print -r -- "LAYER_SEEN_KEYTIMEOUT=$LAYER_SEEN_KEYTIMEOUT"\n'
            'print -r -- "LAYER_SEEN_THEME_FN=$LAYER_SEEN_THEME_FN"\n'
            'print -r -- "LAYER_SEEN_HISTSIZE=$LAYER_SEEN_HISTSIZE"\n'
            'print -r -- "LAYER_SEEN_BEEP=$LAYER_SEEN_BEEP"\n'
            'print -r -- "MODULE_SET=$+module"\n'
            'print -r -- "LAYER_SET=$+layer"\n'
            'print -r -- "ZSH_CONFIG=$ZSH_CONFIG"\n',
            extra_env={"ZSH_TRACE_FILE": str(trace)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        kv = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)

        # History & bell override fake OMZ's HISTSIZE=2000, SAVEHIST=10000, BEEP=on, HIST_IGNORE_ALL_DUPS=off.
        self.assertEqual(kv["HISTSIZE"], "50000")
        self.assertEqual(kv["SAVEHIST"], "50000")
        self.assertEqual(kv["HIST_IGNORE_ALL_DUPS"], "on")
        self.assertEqual(kv["BEEP"], "off")

        # vi.zsh ran after omz.zsh (overrides OMZ's bindkey -e).
        self.assertEqual(kv["KEYMAP"], "bindkey -A viins main")

        # theme.zsh ran after omz.zsh (compdef existed and recorded _theme theme).
        self.assertIn("_theme theme", kv["COMPDEFS"])

        # env.zsh ran BEFORE omz.zsh (OMZ saw ~/.local/bin in PATH and VISUAL=nvim).
        omz = self.h.read_omz_log()
        self.assertEqual(omz["PATH"].split(":")[0], str(local_bin))
        self.assertEqual(omz["VISUAL"], "nvim")
        self.assertEqual(omz["EDITOR"], "nvim")

        # Layers ran AFTER vi, theme, and history/bell settings.
        self.assertEqual(kv["LAYER_SEEN_KEYTIMEOUT"], "10")
        self.assertEqual(kv["LAYER_SEEN_THEME_FN"], "1")
        self.assertEqual(kv["LAYER_SEEN_HISTSIZE"], "50000")
        self.assertEqual(kv["LAYER_SEEN_BEEP"], "off")

        # Load trace proves omz -> layer -> local ordering.
        self.assertEqual(trace.read_text(encoding="utf-8").splitlines(), ["omz", "layer:alpha", "local"])
        self.assertEqual(kv["LOCAL_SEEN_LAYER"], "from_layer")
        self.assertEqual(kv["LAYER_VAL"], "from_local")

        # Loop variables cleaned up; ZSH_CONFIG preserved.
        self.assertEqual(kv["MODULE_SET"], "0")
        self.assertEqual(kv["LAYER_SET"], "0")
        self.assertEqual(kv["ZSH_CONFIG"], str(self.h.iso.config / "zsh"))

    def test_layers_alphabetical_including_symlinked_dir(self) -> None:
        zsh_cfg = self.h.stage_core(
            layers={
                "zeta": 'ORDER+=(zeta)\n',
                "alpha": 'ORDER+=(alpha)\n',
            }
        )
        # Stow-folded symlinked layer directory sorting between alpha and zeta.
        real_mid = self.h.iso.root / "external_layer"
        real_mid.mkdir()
        (real_mid / "layer.zsh").write_text("ORDER+=(mid)\n", encoding="utf-8")
        (zsh_cfg / "mid").symlink_to(real_mid)

        proc = self.h.run(
            'typeset -ga ORDER=()\n'
            'source "$HOME/.zshrc"\n'
            'print -r -- "${(j:,:)ORDER}"\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "alpha,mid,zeta")

    def test_zsh_disable_layers_matrix(self) -> None:
        self.h.stage_core(
            layers={
                "alpha": "LOADED+=(alpha)\n",
                "alpha2": "LOADED+=(alpha2)\n",
                "beta": "LOADED+=(beta)\n",
                "gamma": "LOADED+=(gamma)\n",
            }
        )
        cases = [
            (None, "alpha,alpha2,beta,gamma"),
            ("", "alpha,alpha2,beta,gamma"),
            ("beta", "alpha,alpha2,gamma"),
            ("alpha gamma", "alpha2,beta"),
            ("alpha,gamma", "alpha2,beta"),
            (" alpha ,  gamma ", "alpha2,beta"),
            # Exact-match only: neither prefix nor superstring matches.
            ("alp", "alpha,alpha2,beta,gamma"),
            ("alpha", "alpha2,beta,gamma"),
        ]
        for disable_val, expected in cases:
            with self.subTest(ZSH_DISABLE_LAYERS=disable_val):
                extra = {"ZSH_DISABLE_LAYERS": disable_val}
                proc = self.h.run(
                    'typeset -ga LOADED=()\n'
                    'source "$HOME/.zshrc"\n'
                    'print -r -- "${(j:,:)LOADED}"\n',
                    extra_env=extra,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.strip(), expected)

    def test_missing_local_zsh_and_directory_guards(self) -> None:
        """Missing local.zsh and directories named local.zsh/ or layer.zsh/ do not fail (Z6)."""
        zsh_cfg = self.h.stage_core(layers={"ok": "LOADED+=(ok)\n"})
        (zsh_cfg / "local.zsh").mkdir()
        (zsh_cfg / "badlayer" / "layer.zsh").mkdir(parents=True)

        proc = self.h.run(
            'typeset -ga LOADED=()\n'
            'source "$HOME/.zshrc"\n'
            'print -r -- "${(j:,:)LOADED}"\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(proc.stdout.strip(), "ok")

    def test_xdg_config_home_with_spaces_and_sh_word_split(self) -> None:
        """Spaces in XDG_CONFIG_HOME work even with SH_WORD_SPLIT active (Z6)."""
        spaced_cfg = self.h.iso.root / "cfg with spaces"
        self.h.stage_core(
            xdg_config_home=spaced_cfg,
            layers={"demo": "LOADED+=(demo)\n"},
            local_zsh="LOCAL_LOADED=yes\n",
        )
        proc = self.h.run(
            'setopt SH_WORD_SPLIT\n'
            'typeset -ga LOADED=()\n'
            'source "$HOME/.zshrc"\n'
            'print -r -- "${(j:,:)LOADED}|$LOCAL_LOADED"\n',
            extra_env={"XDG_CONFIG_HOME": str(spaced_cfg)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "demo|yes")

    def test_xdg_config_home_unset_falls_back_to_home_dot_config(self) -> None:
        default_cfg = self.h.iso.home / ".config"
        self.h.stage_core(xdg_config_home=default_cfg, layers={"home_layer": "OK=1\n"})
        for xdg_val in (None, ""):
            with self.subTest(XDG_CONFIG_HOME=xdg_val):
                proc = self.h.run(
                    'source "$HOME/.zshrc"\n'
                    'print -r -- "$ZSH_CONFIG|$OK"\n',
                    extra_env={"XDG_CONFIG_HOME": xdg_val},
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.strip(), f"{default_cfg / 'zsh'}|1")

    def test_zero_layers_glob_and_layer_file_symlinks(self) -> None:
        """(N-.) glob succeeds with zero layers, loads file symlinks, and skips broken symlinks."""
        self.h.stage_core(layers=None, include_personal_layer=False)
        proc = self.h.run(
            'source "$HOME/.zshrc"\n'
            'print -r -- "LAYER_SET=$+layer|MODULE_SET=$+module"\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(proc.stdout.strip(), "LAYER_SET=0|MODULE_SET=0")

        # File-level symlink layer.zsh -> real file loads; broken symlink is skipped cleanly.
        zsh_cfg = self.h.stage_core(layers=None, include_personal_layer=False)
        real_layer = self.h.iso.root / "external_layer.zsh"
        real_layer.write_text("ORDER+=(filelink)\n", encoding="utf-8")
        (zsh_cfg / "filelink").mkdir()
        (zsh_cfg / "filelink" / "layer.zsh").symlink_to(real_layer)
        (zsh_cfg / "broken").mkdir()
        (zsh_cfg / "broken" / "layer.zsh").symlink_to(self.h.iso.root / "missing_layer.zsh")

        proc2 = self.h.run(
            'typeset -ga ORDER=()\n'
            'source "$HOME/.zshrc"\n'
            'print -r -- "${(j:,:)ORDER}"\n'
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(proc2.stderr, "")
        self.assertEqual(proc2.stdout.strip(), "filelink")

    def test_full_zshrc_without_oh_my_zsh_degrades_cleanly(self) -> None:
        """Full .zshrc startup without oh-my-zsh still configures env, vi, theme, history, layers, local."""
        self.h.stage_core(fake_omz=False, layers={"a": "A=1\n"}, local_zsh="L=1\n")
        proc = self.h.run(
            'source "$HOME/.zshrc"\n'
            'print -r -- "VISUAL=$VISUAL"\n'
            'print -r -- "EDITOR=$EDITOR"\n'
            'print -r -- "KEYMAP=$(bindkey -lL main)"\n'
            'print -r -- "THEME_FN=$+functions[_theme]"\n'
            'print -r -- "HISTSIZE=$HISTSIZE"\n'
            'print -r -- "SAVEHIST=$SAVEHIST"\n'
            'print -r -- "HIST_IGNORE_ALL_DUPS=${options[histignorealldups]}"\n'
            'print -r -- "BEEP=${options[beep]}"\n'
            'print -r -- "A=$A"\n'
            'print -r -- "L=$L"\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        kv = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
        self.assertEqual(kv["VISUAL"], "nvim")
        self.assertEqual(kv["EDITOR"], "nvim")
        self.assertEqual(kv["KEYMAP"], "bindkey -A viins main")
        self.assertEqual(kv["THEME_FN"], "1")
        self.assertEqual(kv["HISTSIZE"], "50000")
        self.assertEqual(kv["SAVEHIST"], "50000")
        self.assertEqual(kv["HIST_IGNORE_ALL_DUPS"], "on")
        self.assertEqual(kv["BEEP"], "off")
        self.assertEqual(kv["A"], "1")
        self.assertEqual(kv["L"], "1")

    def test_layer_early_return_allows_subsequent_layers_and_local(self) -> None:
        """A layer returning early aborts only itself; subsequent layers and local.zsh still run."""
        self.h.stage_core(
            layers={
                "a_skip": "SEEN+=(a_before)\nreturn 0\nSEEN+=(a_after)\n",
                "b_run": "SEEN+=(b)\n",
            },
            local_zsh="SEEN+=(local)\n",
        )
        proc = self.h.run(
            'typeset -ga SEEN=()\n'
            'source "$HOME/.zshrc"\n'
            'print -r -- "${(j:,:)SEEN}"\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(proc.stdout.strip(), "a_before,b,local")

    def test_interactive_zshenv_to_zshrc_startup_honors_disable_layers(self) -> None:
        """Real interactive startup (`zsh -o NO_GLOBAL_RCS -i`) reads .zshenv before .zshrc."""
        assert ZSH is not None
        self.h.stage_core(
            layers={
                "alpha": "LOADED+=(alpha)\n",
                "beta": "LOADED+=(beta)\n",
            },
            local_zsh="LOCAL_OK=1\n",
        )
        (self.h.iso.home / ".zshenv").write_text(
            'export ZSH_DISABLE_LAYERS="alpha"\n',
            encoding="utf-8",
        )
        env = self.h.iso.base_env({"ZDOTDIR": str(self.h.iso.home)})
        proc = subprocess.run(
            [
                ZSH,
                "-o",
                "NO_GLOBAL_RCS",
                "-i",
                "-c",
                'print -r -- "LOADED=${(j:,:)LOADED}|LOCAL=$LOCAL_OK|HIST=$HISTSIZE|KEYMAP=$(bindkey -lL main)"',
            ],
            cwd=str(self.h.iso.root),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(
            proc.stdout.strip(),
            "LOADED=beta|LOCAL=1|HIST=50000|KEYMAP=bindkey -A viins main",
        )

    def test_broken_symlink_and_unreadable_local_zsh_skipped_cleanly(self) -> None:
        """Broken-symlink and unreadable (chmod 000) local.zsh are skipped without error."""
        zsh_cfg = self.h.stage_core(layers={"ok": "OK=1\n"})
        local_zsh = zsh_cfg / "local.zsh"
        local_zsh.symlink_to(self.h.iso.root / "missing_local.zsh")

        proc_broken = self.h.run(
            'source "$HOME/.zshrc"\n'
            'print -r -- "OK=$OK"\n'
        )
        self.assertEqual(proc_broken.returncode, 0, proc_broken.stderr)
        self.assertEqual(proc_broken.stderr, "")
        self.assertEqual(proc_broken.stdout.strip(), "OK=1")

        local_zsh.unlink()
        if os.geteuid() == 0:
            self.skipTest("running as root ignores 0000 file permissions")
        local_zsh.write_text("LOCAL_RAN=1\n", encoding="utf-8")
        local_zsh.chmod(0o000)
        self.addCleanup(lambda p=local_zsh: p.exists() and p.chmod(0o600))

        proc_unreadable = self.h.run(
            'source "$HOME/.zshrc"\n'
            'print -r -- "OK=$OK|LOCAL=${LOCAL_RAN:-}"\n'
        )
        self.assertEqual(proc_unreadable.returncode, 0, proc_unreadable.stderr)
        self.assertEqual(proc_unreadable.stderr, "")
        self.assertEqual(proc_unreadable.stdout.strip(), "OK=1|LOCAL=")

    def test_gitignore_ignores_local_zsh_but_not_env_zsh(self) -> None:
        """zsh/.gitignore ignores zsh/.config/zsh/local.zsh without ignoring tracked modules."""
        git = shutil.which("git")
        if not git:
            self.skipTest("git not installed")
        env = self.h.iso.base_env()
        r_local = subprocess.run(
            [git, "check-ignore", "zsh/.config/zsh/local.zsh"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual(r_local.returncode, 0, r_local.stderr)
        self.assertEqual(r_local.stdout.strip(), "zsh/.config/zsh/local.zsh")

        r_env = subprocess.run(
            [git, "check-ignore", "zsh/.config/zsh/env.zsh"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual(r_env.returncode, 1, r_env.stderr)


if __name__ == "__main__":
    unittest.main()
