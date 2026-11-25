"""Tests for zsh/.zshrc entry point, ordering, history/bell, layers, and local.zsh."""

from __future__ import annotations

import unittest
from pathlib import Path

from tests.zsh.helpers import ZshHarness, requires_zsh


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
            layers={"alpha": 'print -r -- "layer:alpha" >> "$ZSH_TRACE_FILE"\nLAYER_VAL=from_layer\n'},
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
            'print -r -- "MODULE_SET=$+module"\n'
            'print -r -- "LAYER_SET=$+layer"\n'
            'print -r -- "ZSH_CONFIG=$ZSH_CONFIG"\n',
            extra_env={"ZSH_TRACE_FILE": str(trace)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        kv = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)

        # History & bell override fake OMZ's SAVEHIST=10000, BEEP=on, HIST_IGNORE_ALL_DUPS=off.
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
        proc = self.h.run(
            'source "$HOME/.zshrc"\n'
            'print -r -- "$ZSH_CONFIG|$OK"\n',
            extra_env={"XDG_CONFIG_HOME": None},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), f"{default_cfg / 'zsh'}|1")


if __name__ == "__main__":
    unittest.main()
