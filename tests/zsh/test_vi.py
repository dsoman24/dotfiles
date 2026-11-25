"""Tests for zsh/.config/zsh/vi.zsh (keybindings, hooks, cursor shapes, and live PTY ZLE)."""

from __future__ import annotations

import shutil
import subprocess
import unittest

from tests.common import ZSH_CONFIG_DIR
from tests.zsh.helpers import ZshHarness, requires_pty, requires_zsh

VI_ZSH = ZSH_CONFIG_DIR / "vi.zsh"


@requires_zsh
class TestViZsh(unittest.TestCase):
    def setUp(self) -> None:
        self.h = ZshHarness()
        self.addCleanup(self.h.cleanup)

    def test_keymap_timeout_and_bindings(self) -> None:
        proc = self.h.run(
            'bindkey -e\n'  # simulate OMZ setting emacs first
            f'source "{VI_ZSH}"\n'
            'print -r -- "MAIN=$(bindkey -lL main)"\n'
            'print -r -- "KEYTIMEOUT=$KEYTIMEOUT"\n'
            'print -r -- "INIT_IND=$vi_mode_indicator"\n'
            'print -r -- "VIINS_BS=$(bindkey -M viins "^?")"\n'
            'print -r -- "VIINS_CH=$(bindkey -M viins "^H")"\n'
            'print -r -- "VIINS_CW=$(bindkey -M viins "^W")"\n'
            'print -r -- "VIINS_CR=$(bindkey -M viins "^R")"\n'
            'print -r -- "VIINS_DEL=$(bindkey -M viins "^[[3~")"\n'
            'print -r -- "VICMD_DEL=$(bindkey -M vicmd "^[[3~")"\n'
            'print -r -- "VIINS_UP_CSI=$(bindkey -M viins "^[[A")"\n'
            'print -r -- "VIINS_DN_CSI=$(bindkey -M viins "^[[B")"\n'
            'print -r -- "VIINS_UP_SS3=$(bindkey -M viins "^[OA")"\n'
            'print -r -- "VIINS_DN_SS3=$(bindkey -M viins "^[OB")"\n'
            'print -r -- "WIDGET_UP=$+widgets[up-line-or-beginning-search]"\n'
            'print -r -- "WIDGET_DN=$+widgets[down-line-or-beginning-search]"\n'
            'print -r -- "FN_UP=$+functions[up-line-or-beginning-search]"\n'
            'print -r -- "FN_DN=$+functions[down-line-or-beginning-search]"\n'
            'print -r -- "KDCH1=${terminfo[kdch1]:-}"\n'
            'if [[ -n ${terminfo[kdch1]:-} ]]; then\n'
            '  print -r -- "VIINS_KDCH1=$(bindkey -M viins "${terminfo[kdch1]}")"\n'
            '  print -r -- "VICMD_KDCH1=$(bindkey -M vicmd "${terminfo[kdch1]}")"\n'
            'fi\n',
            extra_env={"TERM": "xterm-256color"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        kv = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)

        self.assertEqual(kv["MAIN"], "bindkey -A viins main")
        self.assertEqual(kv["KEYTIMEOUT"], "10")
        self.assertEqual(kv["INIT_IND"], "%F{green}[I]%f")

        self.assertTrue(kv["VIINS_BS"].endswith(" backward-delete-char"), kv["VIINS_BS"])
        self.assertTrue(kv["VIINS_CH"].endswith(" backward-delete-char"), kv["VIINS_CH"])
        self.assertTrue(kv["VIINS_CW"].endswith(" backward-kill-word"), kv["VIINS_CW"])
        self.assertTrue(kv["VIINS_CR"].endswith(" history-incremental-search-backward"), kv["VIINS_CR"])
        self.assertTrue(kv["VIINS_DEL"].endswith(" delete-char"), kv["VIINS_DEL"])
        self.assertTrue(kv["VICMD_DEL"].endswith(" delete-char"), kv["VICMD_DEL"])
        self.assertTrue(kv["VIINS_UP_CSI"].endswith(" up-line-or-beginning-search"), kv["VIINS_UP_CSI"])
        self.assertTrue(kv["VIINS_DN_CSI"].endswith(" down-line-or-beginning-search"), kv["VIINS_DN_CSI"])
        self.assertTrue(kv["VIINS_UP_SS3"].endswith(" up-line-or-beginning-search"), kv["VIINS_UP_SS3"])
        self.assertTrue(kv["VIINS_DN_SS3"].endswith(" down-line-or-beginning-search"), kv["VIINS_DN_SS3"])

        # vi.zsh:24-26: widgets and autoloaded functions must actually be registered.
        self.assertEqual(kv["WIDGET_UP"], "1")
        self.assertEqual(kv["WIDGET_DN"], "1")
        self.assertEqual(kv["FN_UP"], "1")
        self.assertEqual(kv["FN_DN"], "1")

        # Z3: terminfo[kdch1] bound in BOTH viins and vicmd for TERM=xterm-256color.
        self.assertTrue(kv.get("KDCH1"), "Expected non-empty terminfo[kdch1] for TERM=xterm-256color")
        self.assertTrue(kv["VIINS_KDCH1"].endswith(" delete-char"), kv["VIINS_KDCH1"])
        self.assertTrue(kv["VICMD_KDCH1"].endswith(" delete-char"), kv["VICMD_KDCH1"])

    def test_dumb_unset_and_unknown_term_source_cleanly(self) -> None:
        """vi.zsh sources cleanly with dumb, unset, empty, or unknown TERM (Z3/Z4)."""
        for term_val in ("dumb", None, "", "nonexistent-term-xyz"):
            with self.subTest(TERM=term_val):
                proc = self.h.run(
                    f'source "{VI_ZSH}"\n'
                    'print -r -- "$(bindkey -lL main)|$KEYTIMEOUT"\n',
                    extra_env={"TERM": term_val},
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr, "")
                self.assertEqual(proc.stdout.strip(), "bindkey -A viins main|10")

    def test_custom_terminfo_kdch1_binds_both_viins_and_vicmd(self) -> None:
        """Non-^[[3~ terminfo[kdch1] binds delete-char in both viins and vicmd (Z3)."""
        tic = shutil.which("tic")
        if not tic:
            self.skipTest("tic binary not found")

        ti_dir = self.h.iso.root / "terminfo"
        ti_dir.mkdir()
        ti_src = self.h.iso.root / "custom.ti"
        ti_src.write_text("mytestterm|custom test term,\n\tkdch1=\\E[9~,\n", encoding="utf-8")
        subprocess.run([tic, "-o", str(ti_dir), str(ti_src)], check=True, capture_output=True)

        proc_custom = self.h.run(
            f'source "{VI_ZSH}"\n'
            'print -r -- "VIINS=$(bindkey -M viins "^[[9~")"\n'
            'print -r -- "VICMD=$(bindkey -M vicmd "^[[9~")"\n',
            extra_env={"TERM": "mytestterm", "TERMINFO": str(ti_dir)},
        )
        self.assertEqual(proc_custom.returncode, 0, proc_custom.stderr)
        kv = dict(line.split("=", 1) for line in proc_custom.stdout.splitlines() if "=" in line)
        self.assertTrue(kv["VIINS"].endswith(" delete-char"), kv["VIINS"])
        self.assertTrue(kv["VICMD"].endswith(" delete-char"), kv["VICMD"])

    def test_hooks_registered_and_double_source_idempotent(self) -> None:
        proc = self.h.run(
            f'source "{VI_ZSH}"\n'
            f'source "{VI_ZSH}"\n'
            'print -r -- "PREEXEC=${(j:,:)preexec_functions}"\n'
            'zstyle -a zle-keymap-select widgets ks; print -r -- "KS=${(j:,:)ks}"\n'
            'zstyle -a zle-line-pre-redraw widgets pr; print -r -- "PR=${(j:,:)pr}"\n'
            'zstyle -a zle-line-init widgets li; print -r -- "LI=${(j:,:)li}"\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        kv = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)

        self.assertEqual(kv["PREEXEC"].split(",").count("_vi_mode_preexec"), 1)
        self.assertEqual(kv["KS"], "1:_vi_mode_update")
        self.assertEqual(kv["PR"], "1:_vi_mode_update")
        self.assertEqual(kv["LI"], "1:_vi_mode_line_init")

    def test_vi_set_cursor_guards_dumb_and_unset_term(self) -> None:
        """_vi_set_cursor emits DECSCUSR on real TERM, and stays silent on dumb or unset TERM (Z4)."""
        proc = self.h.run(
            f'source "{VI_ZSH}"\n'
            'TERM=xterm-256color; out_real=$(_vi_set_cursor "\\e[6 q")\n'
            'TERM=dumb; out_dumb=$(_vi_set_cursor "\\e[6 q")\n'
            'unset TERM; out_unset=$(_vi_set_cursor "\\e[6 q")\n'
            'TERM=""; out_empty=$(_vi_set_cursor "\\e[6 q")\n'
            'print -r -- "REAL=$out_real"\n'
            'print -r -- "DUMB=$out_dumb"\n'
            'print -r -- "UNSET=$out_unset"\n'
            'print -r -- "EMPTY=$out_empty"\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        kv = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
        self.assertEqual(kv["REAL"], "\x1b[6 q")
        self.assertEqual(kv["DUMB"], "")
        self.assertEqual(kv["UNSET"], "")
        self.assertEqual(kv["EMPTY"], "")

    def test_vi_mode_update_line_init_and_preexec_unit(self) -> None:
        """Unit-test all 4 mode states, no-op fast path, line-init skip/reset, and preexec."""
        cap = self.h.iso.root / "cursor_cap.txt"
        proc = self.h.run(
            f'source "{VI_ZSH}"\n'
            'TERM=xterm-256color\n'
            'typeset -ga zle_calls=()\n'
            'zle() { zle_calls+=("$*"); }\n'
            'run_step() {\n'
            '  local label=$1 fn=$2\n'
            '  zle_calls=()\n'
            f'  "$fn" >| "{cap}"\n'
            f'  local cur=$(<"{cap}")\n'
            '  print -r -- "$label|$vi_mode_indicator|$cur|${(j:,:)zle_calls}"\n'
            '}\n'
            # Already [I], KEYMAP=main -> fast-path no-op (no cursor write, no reset-prompt).
            'KEYMAP=main; REGION_ACTIVE=0; run_step noop_i _vi_mode_update\n'
            # Switch to [N].
            'KEYMAP=vicmd; REGION_ACTIVE=0; run_step to_n _vi_mode_update\n'
            # Repeat [N] -> fast-path no-op.
            'KEYMAP=vicmd; REGION_ACTIVE=0; run_step noop_n _vi_mode_update\n'
            # Switch to charwise visual [V].
            'KEYMAP=vicmd; REGION_ACTIVE=1; run_step to_v _vi_mode_update\n'
            # Switch to linewise visual [V-L].
            'KEYMAP=vicmd; REGION_ACTIVE=2; run_step to_vl _vi_mode_update\n'
            # Back to insert [I].
            'KEYMAP=viins; REGION_ACTIVE=0; run_step to_i _vi_mode_update\n'
            # line-init when already [I]: emits beam cursor, SKIPS zle reset-prompt.
            'run_step init_already_i _vi_mode_line_init\n'
            # line-init when coming from [N]: emits beam cursor, resets indicator AND calls reset-prompt.
            'vi_mode_indicator="%F{blue}[N]%f"\n'
            'run_step init_from_n _vi_mode_line_init\n'
            # preexec emits block cursor.
            'run_step preexec _vi_mode_preexec\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = {}
        for line in proc.stdout.splitlines():
            label, ind, cur, calls = line.split("|", 3)
            rows[label] = (ind, cur, calls)

        self.assertEqual(rows["noop_i"], ("%F{green}[I]%f", "", ""))
        self.assertEqual(rows["to_n"], ("%F{blue}[N]%f", "\x1b[2 q", "reset-prompt"))
        self.assertEqual(rows["noop_n"], ("%F{blue}[N]%f", "", ""))
        self.assertEqual(rows["to_v"], ("%F{magenta}[V]%f", "\x1b[2 q", "reset-prompt"))
        self.assertEqual(rows["to_vl"], ("%F{magenta}[V-L]%f", "\x1b[2 q", "reset-prompt"))
        self.assertEqual(rows["to_i"], ("%F{green}[I]%f", "\x1b[6 q", "reset-prompt"))
        self.assertEqual(rows["init_already_i"], ("%F{green}[I]%f", "\x1b[6 q", ""))
        self.assertEqual(rows["init_from_n"], ("%F{green}[I]%f", "\x1b[6 q", "reset-prompt"))
        self.assertEqual(rows["preexec"], ("%F{green}[I]%f", "\x1b[2 q", ""))

    @requires_pty
    def test_live_pty_mode_transitions_and_cursor_shapes(self) -> None:
        """Real interactive ZLE transitions: [I] -> [N] -> [V] -> [V-L] -> [N] -> Ctrl-C [I] -> exit."""
        zshrc = (
            "setopt PROMPT_SUBST\n"
            f'source "{VI_ZSH}"\n'
            "unsetopt BEEP\n"
            "PROMPT='P:${vi_mode_indicator}>'\n"
        )
        rc, chunks = self.h.run_pty_interactive(
            zshrc,
            [
                (b"hello", b"hello"),
                (b"\x1b", lambda b: b"[N]" in b and b"\x1b[2 q" in b),
                (b"v", b"[V]"),
                (b"V", b"[V-L]"),
                (b"\x1b", b"[N]"),
                (b"\x03", lambda b: b"[I]" in b and b"\x1b[6 q" in b),
                (b"exit 0\r", None),
            ],
            ready_marker=lambda b: b"[I]" in b and b"\x1b[6 q" in b,
        )
        self.assertEqual(rc, 0)
        init_out, _typed, esc_n, vis_v, vis_vl, back_n, ctrlc_i, exit_out = chunks

        # Initial prompt starts in insert mode with beam cursor.
        self.assertIn(b"[I]", init_out)
        self.assertIn(b"\x1b[6 q", init_out)
        # Normal mode switches to block cursor + [N].
        self.assertIn(b"\x1b[2 q", esc_n)
        self.assertIn(b"[N]", esc_n)
        # Visual modes show [V] and [V-L].
        self.assertIn(b"[V]", vis_v)
        self.assertIn(b"[V-L]", vis_vl)
        self.assertIn(b"[N]", back_n)
        # Ctrl-C from normal mode resets next line back to [I] + beam cursor.
        self.assertIn(b"\x1b[6 q", ctrlc_i)
        self.assertIn(b"[I]", ctrlc_i)
        # preexec emits block cursor before executing `exit`.
        self.assertIn(b"\x1b[2 q", exit_out)

    @requires_pty
    def test_live_pty_backspace_ctrl_w_and_vicmd_delete(self) -> None:
        """^? and ^W delete past insert start in viins, and ^[[3~ deletes char in vicmd."""
        out_log = self.h.iso.root / "edit_result.txt"
        zshrc = (
            "setopt PROMPT_SUBST\n"
            f'source "{VI_ZSH}"\n'
            "unsetopt BEEP\n"
            "_n=0\n"
            "precmd() { (( _n++ )); }\n"
            "PROMPT='N${_n}:${vi_mode_indicator}>'\n"
        )
        # 1) Backspace past insert start: type `abc`, Esc -> [N], `a` (insert at end), `\x7f\x7fZ` -> `aZ`.
        # 2) ^W past insert start: type `one two`, Esc -> [N], `a`, `\x17THREE` -> `one THREE`.
        # 3) ^[[3~ in vicmd: type `abcd`, Esc -> [N], `hh` (cursor on `b`), `\x1b[3~` -> `acd`,
        #    and Enter submitted from [N] resets next prompt to [I] + beam cursor.
        rc, chunks = self.h.run_pty_interactive(
            zshrc,
            [
                (f"print -r -- > {out_log} abc".encode(), b"abc"),
                (b"\x1b", b"[N]"),
                (b"a\x7f\x7fZ\r", b"N2:"),
                (f"print -r -- >> {out_log} one two".encode(), b"two"),
                (b"\x1b", b"[N]"),
                (b"a\x17THREE\r", b"N3:"),
                (f"print -r -- >> {out_log} abcd".encode(), b"abcd"),
                (b"\x1b", b"[N]"),
                (b"hh\x1b[3~\r", lambda b: b"N4:" in b and b"[I]" in b and b"\x1b[6 q" in b),
                (b"exit 0\r", None),
            ],
            ready_marker=b"N1:",
        )
        self.assertEqual(rc, 0)
        lines = out_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines, ["aZ", "one THREE", "acd"])
        after_vicmd_enter = chunks[9]
        self.assertIn(b"N4:", after_vicmd_enter)
        self.assertIn(b"[I]", after_vicmd_enter)
        self.assertIn(b"\x1b[6 q", after_vicmd_enter)

    @requires_pty
    def test_live_pty_prefix_history_search(self) -> None:
        """Up/Down prefix search recalls matching entries and skips non-matching history."""
        zshrc = (
            "HISTSIZE=100\n"
            "SAVEHIST=100\n"
            "setopt PROMPT_SUBST HIST_IGNORE_DUPS\n"
            f'source "{VI_ZSH}"\n'
            "unsetopt BEEP\n"
            'print -s -- "echo alpha"\n'
            'print -s -- "print beta"\n'
            'print -s -- "echo gamma"\n'
            "_n=0\n"
            "precmd() { (( _n++ )); }\n"
            "PROMPT='H${_n}:${vi_mode_indicator}>'\n"
        )
        rc, chunks = self.h.run_pty_interactive(
            zshrc,
            [
                (b"echo ", b"echo "),
                (b"\x1b[A", b"gamma"),
                # ZLE optimizes `gamma` -> `alpha` redraw by reusing the trailing `a` (`alph\x1b[1C`).
                (b"\x1b[A", b"alph"),
                (b"\x1b[B", b"gamm"),
                (b"\r", lambda b: b"H2:" in b and b"gamma" in b),
                (b"echo ", b"echo "),
                (b"\x1bOA", b"gamma"),
                (b"\x1bOA", b"alph"),
                (b"\r", lambda b: b"H3:" in b and b"alpha" in b),
                (b"exit 0\r", None),
            ],
            ready_marker=b"H1:",
        )
        self.assertEqual(rc, 0)
        (
            _init,
            _prefix1,
            up1_gamma,
            up2_alpha,
            down_gamma,
            run_gamma,
            _prefix2,
            ss3_up1_gamma,
            ss3_up2_alpha,
            run_alpha,
            _exit_out,
        ) = chunks
        self.assertIn(b"gamma", up1_gamma)
        self.assertIn(b"alph", up2_alpha)
        self.assertIn(b"gamm", down_gamma)
        self.assertIn(b"gamma\r\n", run_gamma)
        self.assertIn(b"gamma", ss3_up1_gamma)
        self.assertIn(b"alph", ss3_up2_alpha)
        self.assertIn(b"alpha\r\n", run_alpha)
        all_out = b"".join(chunks)
        self.assertNotIn(b"beta", all_out)

    @requires_pty
    def test_live_pty_dumb_term_emits_no_cursor_escapes(self) -> None:
        """Live PTY with TERM=dumb never emits DECSCUSR block/beam cursor escapes."""
        zshrc = (
            "setopt PROMPT_SUBST\n"
            f'source "{VI_ZSH}"\n'
            "unsetopt BEEP\n"
            "PROMPT='D:${vi_mode_indicator}>'\n"
        )
        rc, chunks = self.h.run_pty_interactive(
            zshrc,
            [
                (b"hello", b"hello"),
                (b"\x1b", b"[N]"),
                (b"v", b"[V]"),
                (b"\x1b", b"[N]"),
                (b"\x03", b"[I]"),
                (b"exit 0\r", None),
            ],
            ready_marker=b"[I]",
            term="dumb",
        )
        self.assertEqual(rc, 0)
        init_out, _typed, esc_n, vis_v, back_n, ctrlc_i, _exit_out = chunks
        self.assertIn(b"[I]", init_out)
        self.assertIn(b"[N]", esc_n)
        self.assertIn(b"[V]", vis_v)
        self.assertIn(b"[N]", back_n)
        self.assertIn(b"[I]", ctrlc_i)
        all_out = b"".join(chunks)
        self.assertNotIn(b"\x1b[6 q", all_out)
        self.assertNotIn(b"\x1b[2 q", all_out)


if __name__ == "__main__":
    unittest.main()
