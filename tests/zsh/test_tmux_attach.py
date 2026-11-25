"""Tests for zsh/.config/zsh/tmux.zsh opt-in auto-attach and environment/TTY guards."""

from __future__ import annotations

import unittest

from tests.common import ZSH_CONFIG_DIR
from tests.zsh.helpers import ZshHarness, requires_pty, requires_zsh

TMUX_ZSH = ZSH_CONFIG_DIR / "tmux.zsh"


@requires_zsh
class TestTmuxAttach(unittest.TestCase):
    def setUp(self) -> None:
        self.h = ZshHarness()
        self.addCleanup(self.h.cleanup)
        self.h.iso.add_dispatcher(
            "tmux",
            default={"stdout": "ATTACHED\n", "rc": 0},
            log_env=("VISUAL", "EDITOR", "PATH"),
        )

    @requires_pty
    def test_opt_in_values_on_pty(self) -> None:
        for val in ("1", "true", "yes"):
            with self.subTest(ZSH_TMUX_ATTACH=val):
                self.h.iso.clear_calls()
                rc, out = self.h.run_pty_script(
                    f'source "{TMUX_ZSH}"',
                    extra_env={"ZSH_TMUX_ATTACH": val},
                )
                self.assertEqual(rc, 0, out)
                calls = self.h.iso.read_calls("tmux")
                self.assertEqual(len(calls), 1, calls)
                self.assertEqual(calls[0]["argv"], ["new-session", "-A", "-s", "session"])

    @requires_pty
    def test_opt_out_and_invalid_values_never_call_tmux(self) -> None:
        for val in (None, "", "0", "false", "no", "2", "TRUE", "Yes"):
            with self.subTest(ZSH_TMUX_ATTACH=val):
                self.h.iso.clear_calls()
                rc, out = self.h.run_pty_script(
                    f'source "{TMUX_ZSH}"',
                    extra_env={"ZSH_TMUX_ATTACH": val},
                )
                self.assertEqual(rc, 0, out)
                self.assertEqual(self.h.iso.read_calls("tmux"), [])

    @requires_pty
    def test_suppression_env_guards_block_attach_on_pty(self) -> None:
        cases = [
            ("inside_tmux", {"TMUX": "/tmp/tmux-1000/default,123,0"}),
            ("inside_nvim", {"NVIM": "/tmp/nvim.1234.0"}),
            ("vscode_injection", {"VSCODE_INJECTION": "1"}),
            ("term_program_vscode", {"TERM_PROGRAM": "vscode"}),
            ("dumb_term", {"TERM": "dumb"}),  # Z7
        ]
        for name, guard_env in cases:
            with self.subTest(guard=name):
                self.h.iso.clear_calls()
                env = {"ZSH_TMUX_ATTACH": "1", **guard_env}
                term = guard_env.get("TERM", "xterm-256color")
                rc, out = self.h.run_pty_script(
                    f'source "{TMUX_ZSH}"',
                    extra_env=env,
                    term=term,
                )
                self.assertEqual(rc, 0, out)
                self.assertEqual(self.h.iso.read_calls("tmux"), [])

    def test_non_tty_never_calls_tmux(self) -> None:
        proc = self.h.run(
            f'source "{TMUX_ZSH}"',
            extra_env={"ZSH_TMUX_ATTACH": "1"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.h.iso.read_calls("tmux"), [])

    @requires_pty
    def test_half_tty_redirections_never_call_tmux(self) -> None:
        """[[ -t 0 && -t 1 ]] blocks attach when only stdin OR only stdout is a TTY."""
        out_file = self.h.iso.root / "stdout_redirect.txt"
        cases = [
            (
                "stdin_non_tty_stdout_tty",
                f'{{ [[ ! -t 0 && -t 1 ]] || exit 99; source "{TMUX_ZSH}"; }} < /dev/null',
            ),
            (
                "stdin_tty_stdout_non_tty",
                f'{{ [[ -t 0 && ! -t 1 ]] || exit 99; source "{TMUX_ZSH}"; }} > "{out_file}"',
            ),
        ]
        for name, script in cases:
            with self.subTest(case=name):
                self.h.iso.clear_calls()
                rc, out = self.h.run_pty_script(
                    script,
                    extra_env={"ZSH_TMUX_ATTACH": "1"},
                )
                self.assertEqual(rc, 0, out)
                self.assertEqual(self.h.iso.read_calls("tmux"), [])

    @requires_pty
    def test_non_vscode_term_program_attaches_normally(self) -> None:
        """Non-vscode TERM_PROGRAM values (e.g. Alacritty) do not suppress attach."""
        for tp in ("Alacritty", "iTerm.app", "Apple_Terminal"):
            with self.subTest(TERM_PROGRAM=tp):
                self.h.iso.clear_calls()
                rc, out = self.h.run_pty_script(
                    f'source "{TMUX_ZSH}"',
                    extra_env={"ZSH_TMUX_ATTACH": "1", "TERM_PROGRAM": tp},
                )
                self.assertEqual(rc, 0, out)
                calls = self.h.iso.read_calls("tmux")
                self.assertEqual(len(calls), 1, calls)
                self.assertEqual(calls[0]["argv"], ["new-session", "-A", "-s", "session"])

    @requires_pty
    def test_missing_tmux_binary_returns_zero_cleanly(self) -> None:
        restricted = self.h.iso.make_restricted_path(exclude=("tmux",), prepend_shims=False)
        rc, out = self.h.run_pty_script(
            f'source "{TMUX_ZSH}"',
            extra_env={"ZSH_TMUX_ATTACH": "1"},
            path=restricted,
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(out, b"")

    @requires_pty
    def test_non_exec_continuation_after_tmux_exits(self) -> None:
        """tmux.zsh invokes tmux without exec so the shell continues after detach or error."""
        for tmux_rc in (0, 1):
            with self.subTest(tmux_rc=tmux_rc):
                self.h.iso.clear_calls()
                self.h.iso.add_dispatcher(
                    "tmux",
                    default={"stdout": "ATTACHED\n", "rc": tmux_rc},
                )
                rc, out = self.h.run_pty_script(
                    f'source "{TMUX_ZSH}"; print -r -- "AFTER:$?"',
                    extra_env={"ZSH_TMUX_ATTACH": "1"},
                )
                self.assertEqual(rc, 0, out)
                calls = self.h.iso.read_calls("tmux")
                self.assertEqual(len(calls), 1, calls)
                self.assertIn(b"ATTACHED", out)
                self.assertIn(f"AFTER:{tmux_rc}".encode(), out)

    @requires_pty
    def test_zshrc_integration_layer_opt_in_local_override_and_finished_env(self) -> None:
        local_bin = self.h.iso.home / ".local" / "bin"
        local_bin.mkdir(parents=True)

        # Layer opts in -> tmux attaches and inherits final env (VISUAL, EDITOR, ~/.local/bin in PATH).
        self.h.stage_core(layers={"autoattach": "ZSH_TMUX_ATTACH=1\n"})
        rc, out = self.h.run_pty_script('source "$HOME/.zshrc"')
        self.assertEqual(rc, 0, out)
        calls = self.h.iso.read_calls("tmux")
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0]["argv"], ["new-session", "-A", "-s", "session"])
        self.assertEqual(calls[0]["env"].get("VISUAL"), "nvim")
        self.assertEqual(calls[0]["env"].get("EDITOR"), "nvim")
        self.assertEqual(calls[0]["env"].get("PATH", "").split(":")[0], str(local_bin))

        # local.zsh overrides layer opt-in back to 0 -> stays put.
        self.h.iso.clear_calls()
        self.h.stage_core(
            layers={"autoattach": "ZSH_TMUX_ATTACH=1\n"},
            local_zsh="ZSH_TMUX_ATTACH=0\n",
        )
        rc2, out2 = self.h.run_pty_script('source "$HOME/.zshrc"')
        self.assertEqual(rc2, 0, out2)
        self.assertEqual(self.h.iso.read_calls("tmux"), [])

        # Disabling the opt-in layer via ZSH_DISABLE_LAYERS -> stays put.
        self.h.iso.clear_calls()
        self.h.stage_core(layers={"autoattach": "ZSH_TMUX_ATTACH=1\n"})
        self.assertFalse((self.h.zsh_config_dir / "local.zsh").exists())
        rc3, out3 = self.h.run_pty_script(
            'source "$HOME/.zshrc"',
            extra_env={"ZSH_DISABLE_LAYERS": "autoattach"},
        )
        self.assertEqual(rc3, 0, out3)
        self.assertEqual(self.h.iso.read_calls("tmux"), [])

    @requires_pty
    def test_zshrc_default_no_layer_local_opt_in_and_local_unset(self) -> None:
        """Default no-layer .zshrc does not attach; local.zsh can opt in or unset a layer opt-in."""
        # Default no-layer .zshrc on PTY stays put.
        self.h.stage_core()
        rc, out = self.h.run_pty_script('source "$HOME/.zshrc"')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.h.iso.read_calls("tmux"), [])

        # local.zsh opt-in with no layers attaches.
        self.h.iso.clear_calls()
        self.h.stage_core(local_zsh="ZSH_TMUX_ATTACH=1\n")
        rc2, out2 = self.h.run_pty_script('source "$HOME/.zshrc"')
        self.assertEqual(rc2, 0, out2)
        calls2 = self.h.iso.read_calls("tmux")
        self.assertEqual(len(calls2), 1, calls2)
        self.assertEqual(calls2[0]["argv"], ["new-session", "-A", "-s", "session"])

        # local.zsh `unset ZSH_TMUX_ATTACH` cancels a layer's opt-in.
        self.h.iso.clear_calls()
        self.h.stage_core(
            layers={"autoattach": "ZSH_TMUX_ATTACH=1\n"},
            local_zsh="unset ZSH_TMUX_ATTACH\n",
        )
        rc3, out3 = self.h.run_pty_script('source "$HOME/.zshrc"')
        self.assertEqual(rc3, 0, out3)
        self.assertEqual(self.h.iso.read_calls("tmux"), [])


if __name__ == "__main__":
    unittest.main()
