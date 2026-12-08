"""Unit and live-tmux tests for tmux.conf and core/*.conf."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import unittest
from pathlib import Path

from tests.common import IsolatedEnv, TMUX_CORE_DIR, TMUX_DIR
from tests.tmux.helpers import (
    CORE_CONF_ORDER,
    TmuxServer,
    make_core_only_conf,
    requires_tmux,
    requires_tmux_server,
    tmux_batch,
    tmux_version,
)

ALL_CORE_FILES = [TMUX_DIR / "tmux.conf", *(TMUX_CORE_DIR / name for name in CORE_CONF_ORDER)]

_BIND_RE = re.compile(r"^bind-key\s+(?P<rep>-r\s+)?-T\s+\S+\s+(?P<key>\S+)\s+(?P<cmd>.+)$")


def _active_lines(path: Path) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for idx, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        out.append((idx, stripped))
    return out


def _parse_bindings(lines: list[str]) -> dict[str, tuple[bool, str]]:
    """Map key -> (is_repeatable, command_str) from `tmux list-keys -T <table>` output."""
    out: dict[str, tuple[bool, str]] = {}
    for ln in lines:
        m = _BIND_RE.match(ln)
        if m:
            out[m.group("key")] = (bool(m.group("rep")), m.group("cmd").strip())
    return out


class TestCoreConfigStatic(unittest.TestCase):
    """Version-independent static and structural checks on tmux.conf + core/*.conf."""

    def test_all_core_files_exist(self) -> None:
        for path in ALL_CORE_FILES:
            self.assertTrue(path.is_file(), f"Missing core config file: {path}")

    def test_balanced_if_endif_and_braces(self) -> None:
        for path in ALL_CORE_FILES:
            if_depth = 0
            block_depth = 0
            for lineno, line in _active_lines(path):
                if line.startswith(("%if ", "%elif ")):
                    if line.startswith("%if "):
                        if_depth += 1
                    else:
                        self.assertGreater(if_depth, 0, f"{path.name}:{lineno}: unmatched %elif")
                elif line == "%else":
                    self.assertGreater(if_depth, 0, f"{path.name}:{lineno}: unmatched %else")
                elif line == "%endif":
                    self.assertGreater(if_depth, 0, f"{path.name}:{lineno}: unmatched %endif")
                    if_depth -= 1

                # Check balanced #{...} delimiters on lines that contain tmux formats.
                if "#{" in line:
                    fmt_depth = 0
                    i = 0
                    while i < len(line):
                        if line[i : i + 2] == "#{":
                            fmt_depth += 1
                            i += 2
                            continue
                        if line[i] == "}" and fmt_depth > 0:
                            fmt_depth -= 1
                        i += 1
                    self.assertEqual(fmt_depth, 0, f"{path.name}:{lineno}: unbalanced #{{...}}")

                # Track standalone command-block braces { ... } used in keybindings
                # (including single-line blocks like `{ send -N 3 Up } { copy-mode -e }`).
                for tok in line.split():
                    if tok == "{":
                        block_depth += 1
                    elif tok == "}":
                        block_depth -= 1
                        self.assertGreaterEqual(block_depth, 0, f"{path.name}:{lineno}: unmatched }}")
            self.assertEqual(if_depth, 0, f"{path.name}: unclosed %if")
            self.assertEqual(block_depth, 0, f"{path.name}: unclosed command block")

    def test_tmux_conf_load_order(self) -> None:
        lines = [line for _, line in _active_lines(TMUX_DIR / "tmux.conf")]
        self.assertTrue(
            any("@tmux_dir" in ln and "#{d:current_file}" in ln for ln in lines),
            "tmux.conf must resolve @tmux_dir via #{d:current_file}",
        )
        sourced = [
            m.group(1)
            for ln in lines
            if (m := re.search(r"source-file\s+-F\s+'#\{@tmux_dir\}/core/([^']+)'", ln))
        ]
        self.assertEqual(tuple(sourced), CORE_CONF_ORDER)
        idx_theme = next(i for i, ln in enumerate(lines) if "core/theme.conf" in ln)
        idx_layers = next(i for i, ln in enumerate(lines) if "scripts/layers.sh" in ln)
        idx_local = next(i for i, ln in enumerate(lines) if "local.conf" in ln)
        idx_listeners = next(i for i, ln in enumerate(lines) if "scripts/theme_listeners.sh" in ln)
        idx_agent_status = next(i for i, ln in enumerate(lines) if "scripts/agent_status.sh --setup" in ln)
        idx_agent_chip = next(i for i, ln in enumerate(lines) if "scripts/agent_status.sh --refresh-chip" in ln)
        self.assertLess(idx_theme, idx_layers)
        self.assertLess(idx_layers, idx_local)
        self.assertLess(idx_local, idx_listeners)
        self.assertLess(idx_local, idx_agent_status)
        self.assertLess(idx_local, idx_agent_chip)
        # layers.sh MUST run synchronously (no -b) so local.conf still loads last
        self.assertTrue(lines[idx_layers].startswith("run-shell "))
        self.assertNotIn("run-shell -b", lines[idx_layers])
        self.assertNotIn(" -b ", lines[idx_layers])
        self.assertIn("-qF", lines[idx_local])
        self.assertIn("run-shell -b", lines[idx_listeners])
        self.assertIn("run-shell -b", lines[idx_agent_status])
        self.assertIn("run-shell -b", lines[idx_agent_chip])
        # --setup runs before --refresh-chip sequentially (via `;`, not `&&`)
        self.assertLess(
            lines[idx_agent_status].index("--setup"),
            lines[idx_agent_chip].index("--refresh-chip"),
        )

    def test_statusbar_fill_gated_for_tmux_3_7(self) -> None:
        in_msg_fmt_if = False
        saw_base_msg = False
        saw_base_cmd = False
        saw_fill_msg = False
        saw_fill_cmd = False
        for lineno, line in _active_lines(TMUX_CORE_DIR / "statusbar.conf"):
            if line == '%if "#{message-format}"':
                in_msg_fmt_if = True
                continue
            if line == "%endif" and in_msg_fmt_if:
                in_msg_fmt_if = False
                continue
            if "set -g message-style " in line:
                saw_base_msg = True
                self.assertNotIn("fill=", line, f"statusbar.conf:{lineno}: ungated fill=")
            if "set -g message-command-style " in line:
                saw_base_cmd = True
                self.assertNotIn("fill=", line, f"statusbar.conf:{lineno}: ungated fill=")
            if "fill=" in line:
                self.assertTrue(in_msg_fmt_if, f"statusbar.conf:{lineno}: fill= outside %if message-format")
                self.assertTrue(saw_base_msg and saw_base_cmd)
                if "message-style" in line:
                    saw_fill_msg = True
                if "message-command-style" in line:
                    saw_fill_cmd = True
        self.assertTrue(saw_fill_msg and saw_fill_cmd)

    def test_statusbar_escaping_and_markers(self) -> None:
        text = (TMUX_CORE_DIR / "statusbar.conf").read_text(encoding="utf-8")
        self.assertIn("#{?window_activity_flag,##,}", text)
        self.assertIn("set -g 'status-format[0]'", text)
        self.assertIn("#[list=left-marker #{E:@status_vcs_style},bold] ‹ ", text)
        self.assertIn("#[list=right-marker #{E:@status_vcs_style},bold] › #[list=on default]", text)
        self.assertIn("#{q:pane_current_path}", text)
        self.assertIn("#{q:@tmux_dir}", text)
        self.assertIn(r"#{s|'|'\\\\''|:#{E:@path_display}}", text)
        self.assertIn(r"#{s|'|'\\\\''|:#{E:@status_vcs_style}}", text)
        self.assertIn("#{?#{==:#{@status_vcs_show},1},#(cd ", text)

    def test_theme_conf_fully_gated_for_tmux_3_8(self) -> None:
        lines = _active_lines(TMUX_CORE_DIR / "theme.conf")
        self.assertEqual(lines[0][1], '%if "#{theme}"')
        self.assertEqual(lines[-1][1], "%endif")
        # No active statements outside the outer %if "#{theme}" ... %endif.
        depth = 0
        for lineno, line in lines:
            if line.startswith("%if "):
                depth += 1
            elif line == "%endif":
                depth -= 1
            else:
                self.assertGreater(depth, 0, f"theme.conf:{lineno}: leaked outside %if theme")
        text = (TMUX_CORE_DIR / "theme.conf").read_text(encoding="utf-8")
        self.assertIn("VCS_LIGHT='bg=##b8cbd0#,fg=##193038'", text)
        self.assertIn("VCS_DARK='bg=##1c5466#,fg=##e8eeec'", text)
        self.assertIn(
            'client-light-theme \'run-shell -b "bash #{q:@tmux_dir}/scripts/theme_ping.sh light #{q:client_tty}"\'',
            text,
        )
        self.assertIn(
            'client-dark-theme \'run-shell -b "bash #{q:@tmux_dir}/scripts/theme_ping.sh dark #{q:client_tty}"\'',
            text,
        )

    def test_panes_zero_fork_and_no_format_injection(self) -> None:
        text = (TMUX_CORE_DIR / "panes.conf").read_text(encoding="utf-8")
        for lineno, line in _active_lines(TMUX_CORE_DIR / "panes.conf"):
            if "pane-border-format" in line:
                self.assertNotIn("#(", line, f"panes.conf:{lineno}: pane-border-format must not fork")
                self.assertIn("#{@agent_label}", line)
                self.assertNotIn("#{E:@agent_label}", line)
        self.assertIn("pane-border-status top", text)

    def test_defaults_and_options_idempotency_invariants(self) -> None:
        defaults = (TMUX_CORE_DIR / "defaults.conf").read_text(encoding="utf-8")
        self.assertIn("set -gqo @status_vcs_show 0", defaults)
        self.assertIn("set -gqo @agent_switcher_preview 0", defaults)
        self.assertIn("set -gqo @status_agents_show 1", defaults)
        for knob in ("@status_extra", "@agent_adapters", "@theme_listeners"):
            self.assertIn(f"set -g {knob} ''", defaults)

        opt_lines = [line for _, line in _active_lines(TMUX_CORE_DIR / "options.conf")]
        idx_reset = opt_lines.index("set -su terminal-features")
        feature_lines = [(i, ln) for i, ln in enumerate(opt_lines) if "set -sa terminal-features " in ln]
        self.assertEqual(len(feature_lines), 7)
        for i, _ in feature_lines:
            self.assertGreater(i, idx_reset, "set -su terminal-features must precede all -sa lines")
        joined = "\n".join(ln for _, ln in feature_lines)
        for feat in (
            "xterm-256color:RGB",
            "alacritty:RGB",
            "xterm*:extkeys",
            "alacritty:extkeys",
            "alacritty:hyperlinks",
            "xterm*:hyperlinks",
            "alacritty:usstyle:sync",
        ):
            self.assertIn(feat, joined)

    def test_keys_and_vcs_repeatability_invariants(self) -> None:
        keys = (TMUX_CORE_DIR / "keys.conf").read_text(encoding="utf-8")
        vcs = (TMUX_CORE_DIR / "vcs.conf").read_text(encoding="utf-8")
        self.assertIn("\nbind n next-window\n", keys)
        self.assertIn("\nbind p previous-window\n", keys)
        self.assertIn("\nbind o swap-pane -D\n", keys)
        for rep in ("H", "J", "K", "L", "Right", "Left", "<", ">"):
            self.assertIn(f"\nbind -r {rep} ", keys)
        self.assertIn("$(tmux show -gv @tmux_dir)/scripts/vcs_popup.py", vcs)
        self.assertIn("\nbind v if -F ", vcs)


class TestThemeConfBootstrapSnippet(unittest.TestCase):
    """Tier-1 POSIX sh test executing core/theme.conf's run-shell snippet directly (no AF_UNIX needed)."""

    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_theme_snip_")
        self.addCleanup(self.iso.cleanup)
        self.iso.add_dispatcher("tmux", default={"stdout": "", "stderr": "", "rc": 0})
        matches = [
            m.group(1)
            for _, ln in _active_lines(TMUX_CORE_DIR / "theme.conf")
            if (m := re.fullmatch(r"run-shell '([^']+)'", ln))
        ]
        self.assertEqual(len(matches), 1, f"Expected 1 single-quoted run-shell in theme.conf, got: {matches}")
        self.snippet = matches[0]

    def _run_snippet(self, extra_env: dict[str, str | None] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/sh", "-c", self.snippet],
            cwd=str(self.iso.root),
            env=self.iso.base_env(extra_env),
            capture_output=True,
            text=True,
            timeout=10.0,
        )

    def test_theme_state_file_bootstrap_matrix_posix_sh(self) -> None:
        state_file = self.iso.state / "theme"
        cases: list[tuple[str, str | None, list[str] | None]] = [
            ("missing", None, None),
            ("empty", "", None),
            ("whitespace_only", "  \t\r\n", None),
            ("invalid", "gruvbox\n", None),
            ("light_no_nl", "solarized-light", ["set", "-s", "theme", "light"]),
            ("light_trailing_ws_crlf", "solarized-light \r\n", ["set", "-s", "theme", "light"]),
            ("light_leading_ws_tab_cr_no_nl", "  solarized-light\t\r", ["set", "-s", "theme", "light"]),
            ("dark_nl", "solarized-dark\n", ["set", "-s", "theme", "dark"]),
            ("multiline", "solarized-light\nsolarized-dark\n", ["set", "-s", "theme", "light"]),
        ]
        for label, content, expected_argv in cases:
            with self.subTest(label=label):
                self.iso.clear_calls()
                if state_file.exists():
                    state_file.unlink()
                if content is not None:
                    state_file.write_text(content, encoding="utf-8")
                res = self._run_snippet()
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stderr, "")
                calls = self.iso.read_calls("tmux")
                if expected_argv is None:
                    self.assertEqual(calls, [])
                else:
                    self.assertEqual([c["argv"] for c in calls], [expected_argv])

        # Unreadable state file -> exits 0, no tmux call (non-root)
        if os.geteuid() != 0:
            self.iso.clear_calls()
            state_file.write_text("solarized-light\n", encoding="utf-8")
            state_file.chmod(0o000)
            self.addCleanup(lambda: state_file.chmod(0o644) if state_file.exists() else None)
            res = self._run_snippet()
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(self.iso.read_calls("tmux"), [])
            state_file.chmod(0o644)

        # Unset XDG_STATE_HOME falls back to $HOME/.local/state/theme
        self.iso.clear_calls()
        home_theme = self.iso.home / ".local" / "state" / "theme"
        home_theme.parent.mkdir(parents=True, exist_ok=True)
        home_theme.write_text("solarized-dark \r\n", encoding="utf-8")
        res = self._run_snippet({"XDG_STATE_HOME": None})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual([c["argv"] for c in self.iso.read_calls("tmux")], [["set", "-s", "theme", "dark"]])


@requires_tmux((3, 5))
class TestCoreConfigLiveBatch(unittest.TestCase):
    """Tier-1 live tmux tests via single-invocation tmux_batch (works in sandboxes)."""

    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_conf_")
        self.addCleanup(self.iso.cleanup)
        self.conf = make_core_only_conf(self.iso.root)

    def _run_batch(
        self,
        commands: list[list[str]],
        *,
        conf: Path | None = None,
        cwd: Path | None = None,
        extra_env: dict[str, str | None] | None = None,
    ) -> list[str]:
        res = tmux_batch(
            conf or self.conf,
            commands,
            env=self.iso.base_env(extra_env),
            cwd=cwd or self.iso.home,
        )
        self.assertEqual(res.returncode, 0, f"tmux failed: stderr={res.stderr!r}\nstdout={res.stdout!r}")
        self.assertEqual(res.stderr.strip(), "", f"unexpected tmux stderr: {res.stderr!r}")
        return res.stdout.splitlines()

    def _load_key_table(self, table: str) -> dict[str, tuple[bool, str]]:
        lines = self._run_batch([["list-keys", "-T", table]])
        return _parse_bindings(lines)

    def test_startup_options_and_defaults(self) -> None:
        checks = [
            ["show-option", "-gv", "base-index"],
            ["show-window-option", "-gv", "pane-base-index"],
            ["show-option", "-gv", "renumber-windows"],
            ["show-window-option", "-gv", "automatic-rename"],
            ["show-window-option", "-gv", "automatic-rename-format"],
            ["show-option", "-gv", "mouse"],
            ["show-window-option", "-gv", "mode-keys"],
            ["show-option", "-gv", "status-keys"],
            ["show-option", "-gv", "prefix-timeout"],
            ["show-option", "-sv", "default-terminal"],
            ["show-option", "-sv", "extended-keys"],
            ["show-option", "-sv", "escape-time"],
            ["show-option", "-gv", "focus-events"],
            ["show-option", "-gv", "history-limit"],
            ["show-option", "-sv", "set-clipboard"],
            ["show-option", "-gv", "prefix"],
            ["show-option", "-gv", "status"],
            ["show-option", "-gv", "status-position"],
            ["show-option", "-gv", "status-interval"],
            ["show-option", "-gv", "status-justify"],
            ["show-option", "-gv", "status-left-length"],
            ["show-option", "-gv", "status-left"],
            ["show-option", "-gv", "status-right-length"],
            ["show-option", "-gv", "window-status-separator"],
            ["show-option", "-gv", "window-status-last-style"],
            ["show-option", "-gv", "popup-style"],
            ["show-option", "-gv", "menu-style"],
            ["show-option", "-gv", "menu-border-style"],
            ["show-window-option", "-gv", "pane-border-status"],
            ["show-option", "-gv", "@status_vcs_show"],
            ["show-option", "-gv", "@agent_title_max"],
            ["show-option", "-gv", "@agent_switcher_preview"],
            ["show-option", "-gv", "@status_agents_show"],
            ["show-option", "-gv", "@status_extra"],
            ["show-option", "-gv", "@agent_adapters"],
            ["show-option", "-gv", "@theme_listeners"],
            ["display-message", "-p", "#{window_index}:#{pane_index}"],
        ]
        out = self._run_batch(checks)
        expected = [
            "1",
            "1",
            "on",
            "on",
            "#{E:@window_name}",
            "on",
            "vi",
            "vi",
            "1000",
            "tmux-256color",
            "on",
            "10",
            "on",
            "10000",
            "on",
            "C-a",
            "on",
            "bottom",
            "5",
            "left",
            "20",
            "[%H:%M %Z] #{?client_prefix,#[fg=red]•#[default],◦} ",
            "150",
            " ",
            "default",
            "default",
            "default",
            "default",
            "top",
            "0",
            "50",
            "0",
            "1",
            "",
            "",
            "",
            "1:1",
        ]
        self.assertEqual(out, expected)

    def test_terminal_features_and_window_renumbering(self) -> None:
        out = self._run_batch(
            [
                ["show-option", "-sv", "terminal-features"],
                ["display-message", "-p", "===WIN==="],
                ["new-window", "-d"],
                ["new-window", "-d"],
                ["kill-window", "-t", ":2"],
                ["list-windows", "-F", "#{window_index}"],
            ]
        )
        sep = out.index("===WIN===")
        feats = out[:sep]
        win_indices = out[sep + 1 :]
        for feat in (
            "xterm-256color:RGB",
            "alacritty:RGB",
            "xterm*:extkeys",
            "alacritty:extkeys",
            "alacritty:hyperlinks",
            "xterm*:hyperlinks",
            "alacritty:usstyle:sync",
        ):
            self.assertEqual(feats.count(feat), 1, f"Expected exactly 1 {feat!r} in {feats}")
        self.assertEqual(win_indices, ["1", "2"])

    def test_keybindings_unbinds_and_repeatability(self) -> None:
        out = self._run_batch(
            [
                ["list-keys", "-T", "prefix"],
                ["display-message", "-p", "===ROOT==="],
                ["list-keys", "-T", "root"],
                ["display-message", "-p", "===COPY==="],
                ["list-keys", "-T", "copy-mode-vi"],
            ]
        )
        i_root = out.index("===ROOT===")
        i_copy = out.index("===COPY===")
        prefix = _parse_bindings(out[:i_root])
        root = _parse_bindings(out[i_root + 1 : i_copy])
        copy = _parse_bindings(out[i_copy + 1 :])

        # Unbound defaults
        for unbound in ("C-b", '"', "%"):
            self.assertNotIn(unbound, prefix, f"prefix {unbound} must be unbound")

        # Exact prefix non-repeatable bindings
        expected_prefix_exact = {
            "C-a": "send-prefix",
            "|": 'split-window -h -c "#{pane_current_path}"',
            "-": 'split-window -v -c "#{pane_current_path}"',
            "c": f"new-window -c {self.iso.home}",
            "n": "next-window",
            "p": "previous-window",
            "o": "swap-pane -D",
            "Up": "copy-mode",
            "Down": 'if-shell -F "#{pane_in_mode}" "send -X cancel"',
            "C-l": "send-keys C-l",
            "r": r'source-file -F "#{@tmux_dir}/tmux.conf" \; display-message "Config reloaded"',
        }
        for key, expected_cmd in expected_prefix_exact.items():
            with self.subTest(table="prefix", key=key):
                self.assertIn(key, prefix)
                rep, cmd = prefix[key]
                self.assertFalse(rep, f"prefix {key} must NOT be repeatable")
                self.assertEqual(cmd, expected_cmd)

        # Prefix g: display-popup exact flags and script command (flag order may vary across tmux builds)
        self.assertIn("g", prefix)
        g_rep, g_cmd = prefix["g"]
        self.assertFalse(g_rep)
        g_tokens = shlex.split(g_cmd)
        self.assertEqual(g_tokens[0], "display-popup")
        self.assertIn("-E", g_tokens)
        self.assertEqual(g_tokens[g_tokens.index("-b") + 1], "rounded")
        self.assertEqual(g_tokens[g_tokens.index("-T") + 1], " VCS: #{window_name} ")
        self.assertEqual(g_tokens[g_tokens.index("-w") + 1], "85%")
        self.assertEqual(g_tokens[g_tokens.index("-h") + 1], "85%")
        self.assertEqual(g_tokens[g_tokens.index("-d") + 1], "#{pane_current_path}")
        self.assertEqual(g_tokens[-1], 'python3 "$(tmux show -gv @tmux_dir)/scripts/vcs_popup.py"')

        # Prefix a: agent switcher display-popup exact flags and script command
        self.assertIn("a", prefix)
        a_rep, a_cmd = prefix["a"]
        self.assertFalse(a_rep)
        a_tokens = shlex.split(a_cmd)
        self.assertEqual(a_tokens[0], "display-popup")
        self.assertIn("-E", a_tokens)
        self.assertEqual(a_tokens[a_tokens.index("-b") + 1], "rounded")
        self.assertEqual(a_tokens[a_tokens.index("-T") + 1], " Agents ")
        self.assertEqual(a_tokens[a_tokens.index("-w") + 1], "80%")
        self.assertEqual(a_tokens[a_tokens.index("-h") + 1], "65%")
        # display-popup -e does NOT expand tmux formats, so SWITCHER_* must not be passed via -e
        self.assertNotIn("-e", a_tokens)
        self.assertEqual(a_tokens[-1], 'python3 "$(tmux show -gv @tmux_dir)/scripts/agent_switcher.py"')

        # Prefix u: one-chord jump to next urgent agent (non-repeatable)
        self.assertIn("u", prefix)
        u_rep, u_cmd = prefix["u"]
        self.assertFalse(u_rep)
        u_tokens = shlex.split(u_cmd)
        self.assertEqual(
            u_tokens,
            [
                "run-shell",
                "-b",
                "bash #{q:@tmux_dir}/scripts/agent_status.sh --jump-next #{q:pane_id} #{q:client_name}",
            ],
        )

        # Prefix A: toggle @status_agents_show + refresh-client -S in both branches
        self.assertIn("A", prefix)
        A_rep, A_cmd = prefix["A"]
        self.assertFalse(A_rep)
        self.assertEqual(
            A_cmd,
            'if-shell -F "#{==:#{@status_agents_show},1}" '
            "{ set-option -g @status_agents_show 0 ;; refresh-client -S } "
            "{ set-option -g @status_agents_show 1 ;; refresh-client -S }",
        )

        # Prefix v: toggle @status_vcs_show + refresh-client -S in both branches
        self.assertIn("v", prefix)
        v_rep, v_cmd = prefix["v"]
        self.assertFalse(v_rep)
        self.assertEqual(
            v_cmd,
            'if-shell -F "#{==:#{@status_vcs_show},1}" '
            "{ set-option -g @status_vcs_show 0 ;; refresh-client -S } "
            "{ set-option -g @status_vcs_show 1 ;; refresh-client -S }",
        )

        # Exact prefix repeatable bindings
        expected_prefix_rep = {
            "H": "resize-pane -L 5",
            "J": "resize-pane -D 5",
            "K": "resize-pane -U 5",
            "L": "resize-pane -R 5",
            "Right": "next-window",
            "Left": "previous-window",
            "<": "swap-window -d -t -1",
            ">": "swap-window -d -t +1",
        }
        for key, expected_cmd in expected_prefix_rep.items():
            with self.subTest(table="prefix", rep=True, key=key):
                self.assertIn(key, prefix)
                rep, cmd = prefix[key]
                self.assertTrue(rep, f"prefix {key} must be repeatable")
                self.assertEqual(cmd, expected_cmd)

        # Exact root bindings
        expected_root = {
            "M-Tab": "last-pane",
            "C-h": 'if-shell -F "#{@is_vim}" "send-keys C-h" "select-pane -L"',
            "C-j": 'if-shell -F "#{@is_vim}" "send-keys C-j" "select-pane -D"',
            "C-k": 'if-shell -F "#{@is_vim}" "send-keys C-k" "select-pane -U"',
            "C-l": 'if-shell -F "#{@is_vim}" "send-keys C-l" "select-pane -R"',
            "WheelUpPane": (
                'if-shell -F "#{||:#{pane_in_mode},#{mouse_any_flag}}" { send-keys -M } '
                '{ if-shell -F "#{alternate_on}" { send-keys -N 3 Up } { copy-mode -e } }'
            ),
            "WheelDownPane": (
                'if-shell -F "#{||:#{pane_in_mode},#{mouse_any_flag}}" { send-keys -M } '
                '{ if-shell -F "#{alternate_on}" { send-keys -N 3 Down } }'
            ),
        }
        for key, expected_cmd in expected_root.items():
            with self.subTest(table="root", key=key):
                self.assertIn(key, root)
                rep, cmd = root[key]
                self.assertFalse(rep)
                self.assertEqual(cmd, expected_cmd)

        # Root MouseDown1Status: opens agent popup on range=user|agents, else default switch-client
        self.assertIn("MouseDown1Status", root)
        ms_rep, ms_cmd = root["MouseDown1Status"]
        self.assertFalse(ms_rep)
        self.assertIn("#{==:#{mouse_status_range},agents}", ms_cmd)
        self.assertIn("display-popup", ms_cmd)
        self.assertIn("agent_switcher.py", ms_cmd)
        self.assertIn("switch-client -t =", ms_cmd)

        # Exact copy-mode-vi bindings
        expected_copy = {
            "v": "send-keys -X begin-selection",
            "C-v": "send-keys -X rectangle-toggle",
            "y": "send-keys -X copy-selection-and-cancel",
            "MouseDragEnd1Pane": "send-keys -X copy-selection",
        }
        for key, expected_cmd in expected_copy.items():
            with self.subTest(table="copy-mode-vi", key=key):
                self.assertIn(key, copy)
                rep, cmd = copy[key]
                self.assertFalse(rep)
                self.assertEqual(cmd, expected_cmd)

    def test_format_expansions_path_display_panes_and_status(self) -> None:
        sub = self.iso.home / "proj" / "o'brien dir"
        sub.mkdir(parents=True)
        sibling = self.iso.root / "home2" / "other"
        sibling.mkdir(parents=True)

        # Extract the exact single-quote-escaping format expression from live status-right
        status_right_val = self._run_batch([["show-option", "-gv", "status-right"]])[0]
        m_quote = re.search(r"#\{s\|'\|'[^|]*\|:#\{E:@path_display\}\}", status_right_val)
        self.assertIsNotNone(m_quote, f"missing path quoting in status-right: {status_right_val}")
        assert m_quote is not None
        path_quote_fmt = m_quote.group(0)
        self.assertEqual(path_quote_fmt, r"#{s|'|'\\''|:#{E:@path_display}}")

        out = self._run_batch(
            [
                # Pane in $HOME
                ["display-message", "-p", "#{E:@path_display}"],
                # Window in subdir under $HOME with space & quote
                ["new-window", "-c", str(sub)],
                ["display-message", "-p", "#{E:@path_display}"],
                ["display-message", "-p", "#{E:@window_name}"],
                ["display-message", "-p", path_quote_fmt],
                # Window in sibling dir starting with $HOME prefix (home2)
                ["new-window", "-c", str(sibling)],
                ["display-message", "-p", "#{E:@path_display}"],
                # Split to test active/inactive pane-border-format + injection safety
                ["split-window", "-h", "-c", str(sibling)],
                ["set-option", "-p", "-t", ".1", "@agent_label", "[Fix ##1 #{pane_id}]"],
                ["display-message", "-p", "-t", ".1", "#{T:pane-border-format}"],
                ["display-message", "-p", "-t", ".2", "#{T:pane-border-format}"],
                # status-right empty when @status_vcs_show=0 and list knobs empty
                ["display-message", "-p", "<#{T:status-right}>"],
                ["set-option", "-g", "@status_extra", " EXTRA "],
                ["display-message", "-p", "<#{T:status-right}>"],
                # window-status formats (+, -, Z zoom flag, M marked flag)
                ["display-message", "-p", "#{T:window-status-current-format}"],
                ["display-message", "-p", "#{T:window-status-format}"],
                ["resize-pane", "-Z"],
                ["display-message", "-p", "#{T:window-status-current-format}"],
                ["select-pane", "-m"],
                ["display-message", "-p", "#{T:window-status-current-format}"],
                # Live expansion of status-format[0]
                ["display-message", "-p", "#{E:status-format[0]}"],
            ]
        )
        self.assertEqual(out[0], "~")
        self.assertEqual(out[1], "~/proj/o'brien dir")
        self.assertEqual(out[2], "o'brien dir")
        # Live quoting of single quote for shell single-quoted argument
        quoted_path = out[3]
        self.assertEqual(quoted_path, r"~/proj/o'\''brien dir")
        recovered = subprocess.check_output(
            ["/bin/sh", "-c", f"printf '%s' '{quoted_path}'"],
            text=True,
        )
        self.assertEqual(recovered, "~/proj/o'brien dir")
        self.assertEqual(out[4], str(sibling))

        # Inactive pane .1: keeps @agent_label literal & has NO active highlight style
        ver = tmux_version()
        active_style = "#[bg=themecyan,fg=#fdf6e3]" if (ver and ver >= (3, 8)) else "#[bg=cyan,fg=white]"
        self.assertIn(" 1 [Fix ##1 #{pane_id}] ", out[5])
        self.assertNotIn("%", out[5])
        self.assertNotIn(active_style, out[5])
        # Active pane .2: has active label style and no label
        self.assertIn(active_style, out[6])
        self.assertIn(" 2 ", out[6])
        self.assertNotIn("[Fix", out[6])

        # status-right empty vs @status_extra
        self.assertEqual(out[7], "<>")
        self.assertEqual(out[8], "< EXTRA >")
        # window-status formats (no +/-, balanced single-space padding, Z zoom flag, M marked flag)
        self.assertRegex(out[9], r"^ 3 \S+ $")
        self.assertEqual(out[10], out[9])
        self.assertNotIn("+", out[9])
        self.assertNotIn("-", out[10])
        self.assertEqual(out[11], out[9] + "Z ")
        self.assertEqual(out[12], out[9] + "ZM ")
        # Live status-format[0] expansion includes overflow markers with resolved @status_vcs_style,
        # active tab flags, and 1-space separator between window chips.
        sf0 = out[13]
        vcs_style = "bg=#1c5466,fg=#e8eeec" if (ver and ver >= (3, 8)) else "bg=colour250,fg=black"
        self.assertIn(f"#[list=left-marker {vcs_style},bold] ‹ ", sf0)
        self.assertIn(f"#[list=right-marker {vcs_style},bold] › #[list=on default]", sf0)
        self.assertIn("◦ ", sf0)
        self.assertIn(out[12], sf0)
        self.assertIn("#[pop-default]#[norange default] #[range=window|", sf0)

    def test_vcs_toggle_and_double_reload_idempotency(self) -> None:
        # Derive toggle command directly from the live loaded `prefix v` binding
        prefix_binds = self._load_key_table("prefix")
        self.assertIn("v", prefix_binds)
        _, v_cmd = prefix_binds["v"]
        m = re.fullmatch(
            r'if-shell -F "([^"]+)" \{ ([^}]+) \} \{ ([^}]+) \}',
            v_cmd,
        )
        self.assertIsNotNone(m, f"Unexpected prefix v binding: {v_cmd}")
        assert m is not None
        cond, branch_true, branch_false = m.group(1), m.group(2).strip(), m.group(3).strip()
        true_parts = [p.strip() for p in branch_true.split(";;")]
        false_parts = [p.strip() for p in branch_false.split(";;")]
        self.assertIn("refresh-client -S", true_parts)
        self.assertIn("refresh-client -S", false_parts)
        # Execute the exact parsed set-option arms (detached batch has no attached client for refresh-client)
        toggle_cmd = ["if-shell", "-F", cond, true_parts[0], false_parts[0]]

        out = self._run_batch(
            [
                ["show-option", "-gv", "@status_vcs_show"],
                toggle_cmd,
                ["show-option", "-gv", "@status_vcs_show"],
                toggle_cmd,
                ["show-option", "-gv", "@status_vcs_show"],
                toggle_cmd,
                ["show-option", "-gv", "@status_vcs_show"],
                # Seed list knobs, reload twice, ensure list knobs reset and @status_vcs_show persists
                ["set-option", "-g", "@status_extra", "stale"],
                ["set-option", "-g", "@agent_adapters", "a.sh"],
                ["set-option", "-g", "@theme_listeners", "l.sh"],
                ["source-file", str(self.conf)],
                ["source-file", str(self.conf)],
                ["show-option", "-gv", "@status_vcs_show"],
                ["show-option", "-gv", "@status_extra"],
                ["show-option", "-gv", "@agent_adapters"],
                ["show-option", "-gv", "@theme_listeners"],
                ["show-option", "-sv", "terminal-features"],
            ]
        )
        self.assertEqual(out[:4], ["0", "1", "0", "1"])
        self.assertEqual(out[4:8], ["1", "", "", ""])
        feats = out[8:]
        self.assertEqual(len(feats), len(set(feats)), f"Duplicate terminal-features on reload: {feats}")
        self.assertEqual(feats.count("alacritty:usstyle:sync"), 1)

    def test_agents_focus_hooks_and_reload_idempotency(self) -> None:
        out = self._run_batch(
            [
                ["set-option", "-g", "@agent_switcher_preview", "1"],
                ["set-option", "-g", "@status_agents_show", "0"],
                ["source-file", str(self.conf)],
                ["source-file", str(self.conf)],
                ["show-option", "-gv", "@agent_switcher_preview"],
                ["show-option", "-gv", "@status_agents_show"],
                ["split-window", "-h"],
                # set-option -puq on an unset @agent_unread is a clean silent no-op (used by --jump-next)
                ["set-option", "-puq", "-t", ".1", "@agent_unread"],
                ["set-option", "-p", "-t", ".1", "@agent_unread", "1"],
                ["select-pane", "-t", ".1"],
                ["display-message", "-p", "after_pane:#{@agent_unread}"],
                ["new-window"],
                ["set-option", "-p", "@agent_unread", "1"],
                ["select-window", "-t", ":1"],
                ["select-window", "-t", ":2"],
                ["display-message", "-p", "after_win:#{@agent_unread}"],
                ["display-message", "-p", "===HOOKS==="],
                ["show-hooks", "-g"],
                ["show-hooks", "-gw"],
            ]
        )
        self.assertEqual(out[0], "1")
        self.assertEqual(out[1], "0")
        self.assertEqual(out[2], "after_pane:")
        self.assertEqual(out[3], "after_win:")
        hooks_lines = out[out.index("===HOOKS===") + 1 :]
        for hook_name in (
            "after-select-pane[90]",
            "after-select-window[90]",
            "client-session-changed[90]",
            "pane-focus-in[90]",
        ):
            matches = [ln for ln in hooks_lines if ln.startswith(hook_name + " ")]
            self.assertEqual(len(matches), 1, f"Expected exactly 1 {hook_name} after reload: {hooks_lines}")
            self.assertIn("#{@agent_unread}", matches[0])
            self.assertIn("agent_status.sh --mark-seen", matches[0])

        for hook_name in ("after-kill-pane[90]", "pane-exited[90]"):
            matches = [ln for ln in hooks_lines if ln.startswith(hook_name + " ")]
            self.assertEqual(len(matches), 1, f"Expected exactly 1 {hook_name} after reload: {hooks_lines}")
            self.assertIn("#{@agent_adapters}", matches[0])
            self.assertIn("agent_status.sh --refresh-chip", matches[0])

    def test_navigation_is_vim_branching(self) -> None:
        # Execute the exact commands loaded from `list-keys -T root` for C-h/C-j/C-k/C-l
        root_binds = self._load_key_table("root")
        nav_cmds: dict[str, list[str]] = {}
        for key, direction in (("C-h", "-L"), ("C-j", "-D"), ("C-k", "-U"), ("C-l", "-R")):
            self.assertIn(key, root_binds)
            argv = shlex.split(root_binds[key][1])
            self.assertEqual(argv, ["if-shell", "-F", "#{@is_vim}", f"send-keys {key}", f"select-pane {direction}"])
            nav_cmds[key] = argv

        # Layout: split horizontally (pane 1 left, pane 2 right), then split pane 2 vertically (pane 2 top-right, pane 3 bottom-right)
        out = self._run_batch(
            [
                ["split-window", "-h"],  # pane 2 on right (active)
                ["split-window", "-v"],  # pane 3 bottom-right (active), pane 2 top-right
                ["display-message", "-p", "#{pane_index}"],  # 3
                # Vertical C-k moves up from pane 3 -> pane 2
                nav_cmds["C-k"],
                ["display-message", "-p", "#{pane_index}"],  # 2
                # Vertical C-j moves down from pane 2 -> pane 3
                nav_cmds["C-j"],
                ["display-message", "-p", "#{pane_index}"],  # 3
                # Mark pane 3 as vim -> C-k stays in pane 3
                ["set-option", "-p", "-t", ".3", "@is_vim", "22222"],
                nav_cmds["C-k"],
                ["display-message", "-p", "#{pane_index}"],  # 3
                # Clear @is_vim on pane 3 -> C-k moves to pane 2
                ["set-option", "-pu", "-t", ".3", "@is_vim"],
                nav_cmds["C-k"],
                ["display-message", "-p", "#{pane_index}"],  # 2
                # Horizontal C-h moves left from pane 2 -> pane 1
                nav_cmds["C-h"],
                ["display-message", "-p", "#{pane_index}"],  # 1
                # Mark pane 1 as vim -> C-l stays in pane 1
                ["set-option", "-p", "-t", ".1", "@is_vim", "12345"],
                nav_cmds["C-l"],
                ["display-message", "-p", "#{pane_index}"],  # 1
                # Clear @is_vim -> C-l moves right to pane 2
                ["set-option", "-pu", "-t", ".1", "@is_vim"],
                nav_cmds["C-l"],
                ["display-message", "-p", "#{pane_index}"],  # 2
            ]
        )
        self.assertEqual(out, ["3", "2", "3", "3", "2", "1", "1", "2"])

    def test_copy_mode_enter_exit_noop(self) -> None:
        # Execute the exact commands loaded from `list-keys -T prefix` for Up and Down
        prefix_binds = self._load_key_table("prefix")
        self.assertIn("Up", prefix_binds)
        self.assertIn("Down", prefix_binds)
        enter_cmd = shlex.split(prefix_binds["Up"][1])
        exit_cmd = shlex.split(prefix_binds["Down"][1])
        self.assertEqual(enter_cmd, ["copy-mode"])
        self.assertEqual(exit_cmd, ["if-shell", "-F", "#{pane_in_mode}", "send -X cancel"])

        out = self._run_batch(
            [
                ["display-message", "-p", "#{pane_in_mode}"],
                enter_cmd,
                ["display-message", "-p", "#{pane_in_mode}"],
                exit_cmd,
                ["display-message", "-p", "#{pane_in_mode}"],
                # Second Down outside copy mode is a clean no-op
                exit_cmd,
                ["display-message", "-p", "#{pane_in_mode}"],
            ]
        )
        self.assertEqual(out, ["0", "1", "0", "0"])

    def test_tmux_conf_entry_symlink_absent_local_and_lazy_overrides(self) -> None:
        # 1. Absent local.conf loads cleanly with 0 stderr and default @agent_title_max
        staged_no_local = self.iso.root / "staged_no_local"
        staged_no_local.mkdir()
        (staged_no_local / "core").symlink_to(TMUX_CORE_DIR)
        (staged_no_local / "scripts").symlink_to(TMUX_DIR / "scripts")
        (staged_no_local / "tmux.conf").symlink_to(TMUX_DIR / "tmux.conf")

        out_no_local = self._run_batch(
            [
                ["show-option", "-gv", "@tmux_dir"],
                ["show-option", "-gv", "@agent_title_max"],
            ],
            conf=staged_no_local / "tmux.conf",
        )
        self.assertEqual(Path(out_no_local[0]).resolve(), staged_no_local.resolve())
        self.assertEqual(out_no_local[1], "50")

        # 2. Present local.conf overrides knobs lazily via #{E:@...} after core has loaded
        staged = self.iso.root / "staged_tmux"
        staged.mkdir()
        (staged / "core").symlink_to(TMUX_CORE_DIR)
        (staged / "scripts").symlink_to(TMUX_DIR / "scripts")
        (staged / "tmux.conf").symlink_to(TMUX_DIR / "tmux.conf")
        (staged / "local.conf").write_text(
            "\n".join(
                [
                    "set -g @agent_title_max 77",
                    "set -g @window_name 'CUSTOM_WIN'",
                    "set -g @path_display 'CUSTOM_PATH'",
                    "set -g @status_vcs_style 'bg=magenta,fg=white'",
                    "set -g @pane_active_label_style 'bg=green,fg=black'",
                    "set -g @status_extra ' LOCAL_EXTRA '",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        out = self._run_batch(
            [
                ["show-option", "-gv", "@tmux_dir"],
                ["show-option", "-gv", "@agent_title_max"],
                ["display-message", "-p", "#{E:automatic-rename-format}"],
                ["display-message", "-p", "#{E:@path_display}"],
                ["display-message", "-p", "#{T:pane-border-format}"],
                ["display-message", "-p", "#{T:status-right}"],
                ["display-message", "-p", "#{E:status-format[0]}"],
            ],
            conf=staged / "tmux.conf",
        )
        self.assertEqual(Path(out[0]).resolve(), staged.resolve())
        self.assertEqual(out[1], "77")
        self.assertEqual(out[2], "CUSTOM_WIN")
        self.assertEqual(out[3], "CUSTOM_PATH")
        self.assertIn("#[bg=green,fg=black]", out[4])
        self.assertEqual(out[5], " LOCAL_EXTRA ")
        self.assertIn("#[list=left-marker bg=magenta,fg=white,bold] ‹ ", out[6])

    def test_pre_3_8_fallback_styles_without_theme_conf(self) -> None:
        # Source defaults..vcs WITHOUT theme.conf to verify pre-3.8 fallback styles
        pre38_conf = self.iso.root / "pre38.conf"
        lines = [f"set -g @tmux_dir '{TMUX_DIR}'"]
        for name in CORE_CONF_ORDER[:-1]:
            lines.append(f"source-file -F '#{{@tmux_dir}}/core/{name}'")
        pre38_conf.write_text("\n".join(lines) + "\n", encoding="utf-8")

        ver = tmux_version()
        has_fill = bool(ver and ver >= (3, 7))
        expected_msg = "bg=cyan,fg=white,fill=cyan" if has_fill else "bg=cyan,fg=white"

        checks = [
            (["show-option", "-gv", "status-style"], "bg=colour240,fg=white"),
            (["show-option", "-gv", "window-status-style"], "fg=white"),
            (["show-option", "-gv", "window-status-current-style"], "bg=cyan,fg=white"),
            (["show-option", "-gv", "window-status-activity-style"], "fg=white"),
            (["show-option", "-gv", "window-status-bell-style"], "fg=white,bold"),
            (["show-option", "-gv", "@window_agent_attn_style"], "bg=colour52,fg=white"),
            (["show-option", "-gv", "@window_agent_attn_fg"], "fg=colour217,bold"),
            (["show-option", "-gv", "@window_agent_wait_fg"], "fg=yellow"),
            (["show-option", "-gv", "@window_agent_work_fg"], "fg=cyan"),
            (["show-option", "-gv", "@window_agent_idle_fg"], "fg=colour250"),
            (["show-option", "-gv", "@window_bell_fg"], "fg=red,bold"),
            (["show-option", "-gv", "@pane_active_label_style"], "bg=cyan,fg=white"),
            (["show-option", "-gv", "@status_vcs_style"], "bg=colour250,fg=black"),
            (["show-option", "-gv", "message-style"], expected_msg),
            (["show-option", "-gv", "message-command-style"], expected_msg),
            (["show-window-option", "-gv", "mode-style"], "bg=cyan,fg=white"),
            (["show-window-option", "-gv", "copy-mode-match-style"], "bg=cyan,fg=white"),
            (["show-option", "-gv", "pane-active-border-style"], "fg=white"),
            (["show-option", "-gv", "popup-border-style"], "default"),
            (["show-option", "-gv", "popup-style"], "default"),
            (["show-option", "-gv", "menu-style"], "default"),
            (["show-option", "-gv", "menu-border-style"], "default"),
        ]
        out = self._run_batch([cmd for cmd, _ in checks], conf=pre38_conf)
        self.assertEqual(out, [exp for _, exp in checks])

    @requires_tmux((3, 8))
    def test_theme_3_8_palette_styles_hooks_and_vcs_style(self) -> None:
        palette_checks = [
            ("dark-theme-black", "#002b36"),
            ("dark-theme-white", "#eee8d5"),
            ("dark-theme-dark-grey", "#073642"),
            ("dark-theme-light-grey", "#586e75"),
            ("light-theme-black", "#073642"),
            ("light-theme-white", "#fdf6e3"),
            ("light-theme-dark-grey", "#eee8d5"),
            ("light-theme-light-grey", "#93a1a1"),
            ("dark-theme-green", "#859900"),
            ("light-theme-green", "#859900"),
            ("dark-theme-yellow", "#b58900"),
            ("light-theme-yellow", "#b58900"),
            ("dark-theme-red", "#dc322f"),
            ("light-theme-red", "#dc322f"),
            ("dark-theme-blue", "#268bd2"),
            ("light-theme-blue", "#268bd2"),
            ("dark-theme-cyan", "#2aa198"),
            ("light-theme-cyan", "#2aa198"),
            ("dark-theme-magenta", "#d33682"),
            ("light-theme-magenta", "#d33682"),
        ]
        style_checks = [
            (["show-option", "-gv", "status-style"], "bg=themedarkgrey,fg=default"),
            (["show-option", "-gv", "window-status-style"], "fg=default"),
            (["show-option", "-gv", "window-status-current-style"], "bg=themecyan,fg=#fdf6e3"),
            (["show-option", "-gv", "window-status-activity-style"], "fg=default"),
            (["show-option", "-gv", "window-status-bell-style"], "fg=default,bold"),
            (["show-option", "-gv", "@pane_active_label_style"], "bg=themecyan,fg=#fdf6e3"),
            (["show-option", "-gv", "message-style"], "bg=themecyan,fg=#fdf6e3,fill=themecyan"),
            (["show-option", "-gv", "message-command-style"], "bg=themecyan,fg=#fdf6e3,fill=themecyan"),
            (["show-window-option", "-gv", "mode-style"], "bg=themecyan,fg=#fdf6e3"),
            (["show-window-option", "-gv", "copy-mode-match-style"], "bg=themecyan,fg=#fdf6e3"),
            (["show-option", "-gv", "popup-border-style"], "fg=themecyan"),
            (["show-option", "-gv", "pane-active-border-style"], "fg=themecyan"),
        ]
        commands: list[list[str]] = [
            ["show-option", "-sv", "theme"],
            *(["show-option", "-sv", name] for name, _ in palette_checks),
            ["show-option", "-gv", "@theme_bg_light"],
            ["show-option", "-gv", "@theme_bg_dark"],
            *(cmd for cmd, _ in style_checks),
            ["set-option", "-s", "theme", "light"],
            ["display-message", "-p", "#{E:@status_vcs_style}"],
            ["display-message", "-p", "#{E:@window_agent_attn_style}"],
            ["display-message", "-p", "#{E:@window_agent_attn_fg}"],
            ["display-message", "-p", "#{E:@window_agent_wait_fg}"],
            ["display-message", "-p", "#{E:@window_agent_work_fg}"],
            ["display-message", "-p", "#{E:@window_agent_idle_fg}"],
            ["display-message", "-p", "#{E:@window_bell_fg}"],
            ["set-option", "-s", "theme", "dark"],
            ["display-message", "-p", "#{E:@status_vcs_style}"],
            ["display-message", "-p", "#{E:@window_agent_attn_style}"],
            ["display-message", "-p", "#{E:@window_agent_attn_fg}"],
            ["display-message", "-p", "#{E:@window_agent_wait_fg}"],
            ["display-message", "-p", "#{E:@window_agent_work_fg}"],
            ["display-message", "-p", "#{E:@window_agent_idle_fg}"],
            ["display-message", "-p", "#{E:@window_bell_fg}"],
            ["set-option", "-s", "theme", "detect"],
            ["display-message", "-p", "#{E:@status_vcs_style}"],
            ["display-message", "-p", "#{E:@window_agent_attn_style}"],
            ["show-hooks", "-g"],
        ]
        out = self._run_batch(commands)
        expected_prefix = [
            "detect",
            *(val for _, val in palette_checks),
            "#fdf6e3",
            "#002b36",
            *(val for _, val in style_checks),
            "bg=#b8cbd0,fg=#193038",
            "bg=#f0cac7,fg=#5c161d",
            "fg=#b82328,bold",
            "fg=#a66a00",
            "fg=#1e827a",
            "fg=#839496",
            "fg=#c42b2b,bold",
            "bg=#1c5466,fg=#e8eeec",
            "bg=#522029,fg=#fdf6e3",
            "fg=#ffa39e,bold",
            "fg=#e0a938",
            "fg=#2aa198",
            "fg=#657b83",
            "fg=#e06c75,bold",
            "bg=#1c5466,fg=#e8eeec",
            "bg=#522029,fg=#fdf6e3",
        ]
        self.assertEqual(out[: len(expected_prefix)], expected_prefix)
        hook_lines = out[len(expected_prefix) :]
        for mode in ("light", "dark"):
            hook_name = f"client-{mode}-theme"
            matches = [ln for ln in hook_lines if ln.startswith((f"{hook_name} ", f"{hook_name}["))]
            self.assertEqual(len(matches), 1, f"Expected exactly 1 {hook_name} hook: {hook_lines}")
            self.assertIn(
                f'run-shell -b "bash #{{q:@tmux_dir}}/scripts/theme_ping.sh {mode} #{{q:client_tty}}"',
                matches[0],
            )

    @requires_tmux((3, 8))
    def test_window_agent_state_tab_rendering_and_bell_subsumption(self) -> None:
        # 6 windows: 1=active, 2=needs_attention, 3=waiting, 4=working, 5=idle, 6=bell window
        out = self._run_batch(
            [
                ["rename-window", "-t", ":1", "cur"],
                ["new-window", "-d", "-n", "attn"],
                ["new-window", "-d", "-n", "wait"],
                ["new-window", "-d", "-n", "work"],
                ["new-window", "-d", "-n", "idle"],
                ["new-window", "-d", "-n", "bell", "/bin/sh -c 'printf \"\\a\"; sleep 5'"],
                ["set-option", "-w", "-t", ":2", "@window_agent_state", "needs_attention"],
                ["set-option", "-w", "-t", ":3", "@window_agent_state", "waiting"],
                ["set-option", "-w", "-t", ":4", "@window_agent_state", "working"],
                ["set-option", "-w", "-t", ":5", "@window_agent_state", "idle"],
                ["run-shell", "sleep 0.15"],
                # Dark theme: inspect full status-format[0] with real bell on :6
                ["set-option", "-s", "theme", "dark"],
                ["display-message", "-p", "-t", ":6", "BELL_FLAG:#{window_bell_flag}"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                # Light theme: rose tint and glyph colors adapt automatically
                ["set-option", "-s", "theme", "light"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                # Setting @window_agent_state=idle on bell window keeps toned-down bell visible
                ["set-option", "-w", "-t", ":6", "@window_agent_state", "idle"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                # Setting active @window_agent_state=waiting on bell window subsumes raw BEL (!) & bell style
                ["set-option", "-w", "-t", ":6", "@window_agent_state", "waiting"],
                ["display-message", "-p", "-t", ":6", "BELL_FLAG_AFTER:#{window_bell_flag}"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                # Active window with idle/needs_attention keeps cyan bg and renders crisp glyph
                ["set-option", "-w", "-t", ":1", "@window_agent_state", "idle"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                ["set-option", "-w", "-t", ":1", "@window_agent_state", "needs_attention"],
                ["display-message", "-p", "#{E:status-format[0]}"],
            ]
        )
        self.assertEqual(out[0], "BELL_FLAG:1")
        dark_sf0 = out[1]
        light_sf0 = out[2]
        idle_bell_sf0 = out[3]
        self.assertEqual(out[4], "BELL_FLAG_AFTER:1")
        subsumed_sf0 = out[5]
        active_idle_sf0 = out[6]
        active_attn_sf0 = out[7]

        # Dark theme checks: rose tint on :2, quiet glyphs on :3/:4/:5, toned-down bell on :6, spaced chips
        self.assertIn(
            "#[range=window|1 list=focus bg=themecyan,fg=#fdf6e3]#[push-default] 1 cur #[pop-default]#[norange list=on default] ",
            dark_sf0,
        )
        self.assertIn(
            "#[range=window|2 fg=default bg=#522029,fg=#fdf6e3]#[push-default] 2 attn #[fg=#ffa39e,bold]●#[default] #[pop-default]#[norange default] ",
            dark_sf0,
        )
        self.assertIn(
            "#[range=window|3 fg=default]#[push-default] 3 wait #[fg=#e0a938]◉#[default] #[pop-default]#[norange default] ",
            dark_sf0,
        )
        self.assertIn(
            "#[range=window|4 fg=default]#[push-default] 4 work #[fg=#2aa198]◐#[default] #[pop-default]#[norange default] ",
            dark_sf0,
        )
        self.assertIn(
            "#[range=window|5 fg=default]#[push-default] 5 idle #[fg=#657b83]○#[default] #[pop-default]#[norange default] ",
            dark_sf0,
        )
        self.assertIn(
            "#[range=window|6 fg=default fg=default,bold]#[push-default] 6 bell #[fg=#e06c75,bold]!#[default] #[pop-default]#[norange default]",
            dark_sf0,
        )

        # Light theme checks
        self.assertIn(
            "#[range=window|2 fg=default bg=#f0cac7,fg=#5c161d]#[push-default] 2 attn #[fg=#b82328,bold]●#[default] #[pop-default]#[norange default] ",
            light_sf0,
        )
        self.assertIn(
            "#[range=window|3 fg=default]#[push-default] 3 wait #[fg=#a66a00]◉#[default] #[pop-default]#[norange default] ",
            light_sf0,
        )
        self.assertIn(
            "#[range=window|4 fg=default]#[push-default] 4 work #[fg=#1e827a]◐#[default] #[pop-default]#[norange default] ",
            light_sf0,
        )
        self.assertIn(
            "#[range=window|5 fg=default]#[push-default] 5 idle #[fg=#839496]○#[default] #[pop-default]#[norange default] ",
            light_sf0,
        )
        self.assertIn(
            "#[range=window|6 fg=default fg=default,bold]#[push-default] 6 bell #[fg=#c42b2b,bold]!#[default] #[pop-default]#[norange default]",
            light_sf0,
        )

        # Idle agent window with real BEL still shows toned-down bell indicator
        self.assertIn(
            "#[range=window|6 fg=default fg=default,bold]#[push-default] 6 bell #[fg=#c42b2b,bold]!#[default] #[pop-default]#[norange default]",
            idle_bell_sf0,
        )

        # Bell window with active @window_agent_state=waiting subsumes raw BEL style & '!'
        self.assertIn(
            "#[range=window|6 fg=default]#[push-default] 6 bell #[fg=#a66a00]◉#[default] #[pop-default]#[norange default]",
            subsumed_sf0,
        )
        self.assertNotIn(" 6 bell #[fg=#c42b2b,bold]!", subsumed_sf0)

        # Active window stays cyan (no rose tint) with crisp ○ / bold ●
        self.assertIn(
            "#[range=window|1 list=focus bg=themecyan,fg=#fdf6e3]#[push-default] 1 cur ○ #[pop-default]#[norange list=on default] ",
            active_idle_sf0,
        )
        self.assertIn(
            "#[range=window|1 list=focus bg=themecyan,fg=#fdf6e3]#[push-default] 1 cur #[bold]●#[nobold] #[pop-default]#[norange list=on default] ",
            active_attn_sf0,
        )


@requires_tmux_server((3, 8))
class TestCoreConfigMultiClientServer(unittest.TestCase):
    """Tier-2 persistent server tests requiring AF_UNIX connect (run-shell -> tmux)."""

    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_srv_")
        self.addCleanup(self.iso.cleanup)
        self.conf = make_core_only_conf(self.iso.root)

    def test_theme_state_file_bootstrap_matrix(self) -> None:
        cases = [
            ("missing", None, "detect"),
            ("empty", "", "detect"),
            ("whitespace_only", "  \t\r\n", "detect"),
            ("invalid", "gruvbox\n", "detect"),
            ("light_no_nl", "solarized-light", "light"),
            ("light_trailing_ws_crlf", "solarized-light \r\n", "light"),
            ("dark_nl", "solarized-dark\n", "dark"),
            ("multiline", "solarized-light\nsolarized-dark\n", "light"),
        ]
        state_file = self.iso.state / "theme"
        for label, content, expected in cases:
            with self.subTest(label=label):
                if state_file.exists():
                    state_file.unlink()
                if content is not None:
                    state_file.write_text(content, encoding="utf-8")
                with TmuxServer(self.conf, env=self.iso.base_env()) as srv:
                    got = srv.display("#{theme}")
                    self.assertEqual(got, expected)

    def test_full_tmux_conf_loads_and_disables_layers(self) -> None:
        staged = self.iso.root / "staged_layers"
        staged.mkdir()
        (staged / "core").symlink_to(TMUX_CORE_DIR)
        (staged / "scripts").symlink_to(TMUX_DIR / "scripts")
        (staged / "tmux.conf").symlink_to(TMUX_DIR / "tmux.conf")
        (staged / "alpha").mkdir()
        (staged / "alpha" / "init.conf").write_text("set -g @layer_alpha 1\n", encoding="utf-8")
        (staged / "beta").mkdir()
        (staged / "beta" / "init.conf").write_text(
            "set -g @layer_beta 1\nset -g @override_me from_layer\n",
            encoding="utf-8",
        )
        (staged / "local.conf").write_text("set -g @override_me from_local\n", encoding="utf-8")

        env = self.iso.base_env({"TMUX_DISABLE_LAYERS": "alpha"})
        with TmuxServer(staged / "tmux.conf", env=env) as srv:
            self.assertEqual(srv.display("#{@layer_alpha}"), "")
            self.assertEqual(srv.display("#{@layer_beta}"), "1")
            self.assertEqual(srv.display("#{@override_me}"), "from_local")


if __name__ == "__main__":
    unittest.main()
