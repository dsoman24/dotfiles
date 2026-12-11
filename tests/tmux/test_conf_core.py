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
    TmuxIsoTestCase,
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
        if stripped and not stripped.startswith("#"):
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
    """Version-independent structural checks on tmux.conf + core/*.conf."""

    def test_balanced_if_endif_and_braces(self) -> None:
        for path in ALL_CORE_FILES:
            self.assertTrue(path.is_file(), f"Missing core config file: {path}")
            if_depth = block_depth = 0
            for lineno, line in _active_lines(path):
                if line.startswith("%if "):
                    if_depth += 1
                elif line.startswith(("%elif ", "%else")):
                    self.assertGreater(if_depth, 0, f"{path.name}:{lineno}: unmatched {line.split()[0]}")
                elif line == "%endif":
                    self.assertGreater(if_depth, 0, f"{path.name}:{lineno}: unmatched %endif")
                    if_depth -= 1

                if "#{" in line:
                    fmt_depth = i = 0
                    while i < len(line):
                        if line[i : i + 2] == "#{":
                            fmt_depth += 1
                            i += 2
                            continue
                        if line[i] == "}" and fmt_depth > 0:
                            fmt_depth -= 1
                        i += 1
                    self.assertEqual(fmt_depth, 0, f"{path.name}:{lineno}: unbalanced #{{...}}")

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
        self.assertTrue(any("@tmux_dir" in ln and "#{d:current_file}" in ln for ln in lines))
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
        idx_setup = next(i for i, ln in enumerate(lines) if "scripts/agent_status.sh --setup" in ln)
        idx_chip = next(i for i, ln in enumerate(lines) if "scripts/agent_status.sh --refresh-chip" in ln)
        self.assertLess(idx_theme, idx_layers)
        self.assertLess(idx_layers, idx_local)
        self.assertLess(idx_local, idx_listeners)
        self.assertLess(idx_local, idx_setup)
        self.assertLess(idx_local, idx_chip)
        self.assertTrue(lines[idx_layers].startswith("run-shell "))
        self.assertNotIn(" -b ", lines[idx_layers])
        self.assertIn("-qF", lines[idx_local])
        self.assertIn("run-shell -b", lines[idx_listeners])
        self.assertIn("run-shell -b", lines[idx_setup])
        self.assertIn("run-shell -b", lines[idx_chip])
        self.assertLess(lines[idx_setup].index("--setup"), lines[idx_chip].index("--refresh-chip"))

    def test_version_gates(self) -> None:
        # tmux 3.7+ fill= gated behind %if "#{message-format}"
        in_if = saw_msg = saw_cmd = saw_fill_msg = saw_fill_cmd = False
        for lineno, line in _active_lines(TMUX_CORE_DIR / "statusbar.conf"):
            if line == '%if "#{message-format}"':
                in_if = True
                continue
            if line == "%endif" and in_if:
                in_if = False
                continue
            if "set -g message-style " in line:
                saw_msg = True
                self.assertNotIn("fill=", line, f"statusbar.conf:{lineno}: ungated fill=")
            if "set -g message-command-style " in line:
                saw_cmd = True
                self.assertNotIn("fill=", line, f"statusbar.conf:{lineno}: ungated fill=")
            if "fill=" in line:
                self.assertTrue(in_if and saw_msg and saw_cmd, f"statusbar.conf:{lineno}: fill= outside %if")
                saw_fill_msg |= "message-style" in line
                saw_fill_cmd |= "message-command-style" in line
        self.assertTrue(saw_fill_msg and saw_fill_cmd)

        # tmux 3.8+ theme.conf fully enclosed in outer %if "#{theme}" ... %endif
        tlines = _active_lines(TMUX_CORE_DIR / "theme.conf")
        self.assertEqual(tlines[0][1], '%if "#{theme}"')
        self.assertEqual(tlines[-1][1], "%endif")
        depth = 0
        for lineno, line in tlines:
            if line.startswith("%if "):
                depth += 1
            elif line == "%endif":
                depth -= 1
            else:
                self.assertGreater(depth, 0, f"theme.conf:{lineno}: leaked outside %if theme")


class TestThemeConfBootstrapSnippet(TmuxIsoTestCase):
    """Tier-1 POSIX sh test executing core/theme.conf's run-shell snippet directly."""

    iso_prefix = "tmux_theme_snip_"

    def setUp(self) -> None:
        super().setUp()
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
                self.assertEqual((res.returncode, res.stderr), (0, ""))
                calls = [c["argv"] for c in self.iso.read_calls("tmux")]
                self.assertEqual(calls, [] if expected_argv is None else [expected_argv])

        if os.geteuid() != 0:
            self.iso.clear_calls()
            state_file.write_text("solarized-light\n", encoding="utf-8")
            state_file.chmod(0o000)
            self.addCleanup(lambda: state_file.chmod(0o644) if state_file.exists() else None)
            res = self._run_snippet()
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(self.iso.read_calls("tmux"), [])
            state_file.chmod(0o644)

        self.iso.clear_calls()
        home_theme = self.iso.home / ".local" / "state" / "theme"
        home_theme.parent.mkdir(parents=True, exist_ok=True)
        home_theme.write_text("solarized-dark \r\n", encoding="utf-8")
        res = self._run_snippet({"XDG_STATE_HOME": None})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual([c["argv"] for c in self.iso.read_calls("tmux")], [["set", "-s", "theme", "dark"]])


@requires_tmux((3, 5))
class TestCoreConfigLiveBatch(TmuxIsoTestCase):
    """Tier-1 live tmux tests via single-invocation tmux_batch (works in sandboxes)."""

    iso_prefix = "tmux_conf_"

    def setUp(self) -> None:
        super().setUp()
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
        return _parse_bindings(self._run_batch([["list-keys", "-T", table]]))

    def test_startup_options_and_defaults(self) -> None:
        checks = [
            (["show-option", "-gv", "base-index"], "1"),
            (["show-window-option", "-gv", "pane-base-index"], "1"),
            (["show-window-option", "-gv", "automatic-rename-format"], "#{E:@window_name}"),
            (["show-option", "-gv", "prefix"], "C-a"),
            (["show-option", "-gv", "status-left"], "[%H:%M %Z] #{?client_prefix,#[fg=red]•#[default],◦} "),
            (["show-window-option", "-gv", "pane-border-status"], "top"),
            (["show-option", "-gv", "@status_vcs_show"], "0"),
            (["show-option", "-gv", "@vcs_popup_diff_mode"], "unified"),
            (["show-option", "-gv", "@vcs_popup_jj_revset"], ""),
            (["show-option", "-gv", "@agent_title_max"], "50"),
            (["show-option", "-gv", "@agent_switcher_preview"], "0"),
            (["show-option", "-gv", "@status_agents_show"], "1"),
            (["show-option", "-gv", "@status_extra"], ""),
            (["show-option", "-gv", "@agent_adapters"], ""),
            (["show-option", "-gv", "@theme_listeners"], ""),
            (["display-message", "-p", "#{window_index}:#{pane_index}"], "1:1"),
        ]
        out = self._run_batch([c for c, _ in checks] + [["show-window-option", "-gv", "pane-border-format"]])
        self.assertEqual(out[:-1], [exp for _, exp in checks])
        pbf = out[-1]
        self.assertNotIn("#(", pbf)
        self.assertIn("#{@agent_label}", pbf)
        self.assertNotIn("#{E:@agent_label}", pbf)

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
        feats, win_indices = out[:sep], out[sep + 1 :]
        for feat in (
            "alacritty:RGB:extkeys:hyperlinks:usstyle:sync",
            "xterm-256color:RGB",
            "xterm*:extkeys:hyperlinks",
        ):
            self.assertEqual(feats.count(feat), 1, f"Expected 1 {feat!r} in {feats}")
        self.assertEqual(win_indices, ["1", "2"])

    def test_keybindings_and_repeatability(self) -> None:
        out = self._run_batch(
            [
                ["list-keys", "-T", "prefix"],
                ["display-message", "-p", "===ROOT==="],
                ["list-keys", "-T", "root"],
                ["display-message", "-p", "===COPY==="],
                ["list-keys", "-T", "copy-mode-vi"],
            ]
        )
        i_root, i_copy = out.index("===ROOT==="), out.index("===COPY===")
        prefix = _parse_bindings(out[:i_root])
        root = _parse_bindings(out[i_root + 1 : i_copy])
        copy = _parse_bindings(out[i_copy + 1 :])

        for unbound in ("C-b", '"', "%"):
            self.assertNotIn(unbound, prefix)

        for key in ("C-a", "|", "-", "c", "n", "p", "o", "Up", "Down", "r", "g", "a", "u", "A", "v"):
            self.assertIn(key, prefix)
            self.assertFalse(prefix[key][0], f"prefix {key} must NOT be repeatable")
        for key in ("H", "J", "K", "L", "Right", "Left", "<", ">"):
            self.assertIn(key, prefix)
            self.assertTrue(prefix[key][0], f"prefix {key} must be repeatable")

        self.assertEqual(prefix["C-a"][1], "send-prefix")
        self.assertIn("tmux.conf", prefix["r"][1])

        # Popups: -E without -e (display-popup -e does not expand tmux formats)
        for key, script_name in (("g", "vcs_popup.py"), ("a", "agent_switcher.py")):
            tokens = shlex.split(prefix[key][1])
            self.assertEqual(tokens[0], "display-popup")
            self.assertIn("-E", tokens)
            self.assertNotIn("-e", tokens)
            self.assertIn(script_name, tokens[-1])
        g_tokens = shlex.split(prefix["g"][1])
        self.assertEqual(g_tokens[g_tokens.index("-w") + 1], "90%")
        self.assertEqual(g_tokens[g_tokens.index("-h") + 1], "90%")

        self.assertIn("agent_status.sh --jump-next", prefix["u"][1])
        self.assertIn("@status_agents_show", prefix["A"][1])
        self.assertIn("@status_vcs_show", prefix["v"][1])

        for key in ("C-h", "C-j", "C-k", "C-l"):
            self.assertIn("@is_vim", root[key][1])
        self.assertIn("MouseDown1Status", root)
        self.assertIn("#{==:#{mouse_status_range},agents}", root["MouseDown1Status"][1])
        self.assertIn("agent_switcher.py", root["MouseDown1Status"][1])
        self.assertIn("switch-client -t =", root["MouseDown1Status"][1])

        for key in ("v", "C-v", "y", "MouseDragEnd1Pane"):
            self.assertIn(key, copy)

    def test_format_expansions_path_display_panes_and_status(self) -> None:
        sub = self.iso.home / "proj" / "o'brien dir"
        sub.mkdir(parents=True)
        sibling = self.iso.root / "home2" / "other"
        sibling.mkdir(parents=True)

        status_right_val = self._run_batch([["show-option", "-gv", "status-right"]])[0]
        m_quote = re.search(r"#\{s\|'\|'[^|]*\|:#\{E:@path_display\}\}", status_right_val)
        self.assertIsNotNone(m_quote, f"missing path quoting in status-right: {status_right_val}")
        assert m_quote is not None
        path_quote_fmt = m_quote.group(0)
        self.assertEqual(path_quote_fmt, r"#{s|'|'\\''|:#{E:@path_display}}")

        out = self._run_batch(
            [
                ["display-message", "-p", "#{E:@path_display}"],
                ["new-window", "-c", str(sub)],
                ["display-message", "-p", "#{E:@path_display}"],
                ["display-message", "-p", "#{E:@window_name}"],
                ["display-message", "-p", path_quote_fmt],
                ["new-window", "-c", str(sibling)],
                ["display-message", "-p", "#{E:@path_display}"],
                ["split-window", "-h", "-c", str(sibling)],
                ["set-option", "-p", "-t", ".1", "@agent_label", "[Fix ##1 #{pane_id}]"],
                ["display-message", "-p", "-t", ".1", "#{T:pane-border-format}"],
                ["display-message", "-p", "-t", ".2", "#{T:pane-border-format}"],
                ["display-message", "-p", "<#{T:status-right}>"],
                ["set-option", "-g", "@status_extra", " EXTRA "],
                ["display-message", "-p", "<#{T:status-right}>"],
                ["display-message", "-p", "#{T:window-status-current-format}"],
                ["display-message", "-p", "#{T:window-status-format}"],
                ["resize-pane", "-Z"],
                ["display-message", "-p", "#{T:window-status-current-format}"],
                ["select-pane", "-m"],
                ["display-message", "-p", "#{T:window-status-current-format}"],
                ["display-message", "-p", "#{E:status-format[0]}"],
            ]
        )
        self.assertEqual(out[0], "~")
        self.assertEqual(out[1], "~/proj/o'brien dir")
        self.assertEqual(out[2], "o'brien dir")
        quoted_path = out[3]
        self.assertEqual(quoted_path, r"~/proj/o'\''brien dir")
        self.assertEqual(
            subprocess.check_output(["/bin/sh", "-c", f"printf '%s' '{quoted_path}'"], text=True),
            "~/proj/o'brien dir",
        )
        self.assertEqual(out[4], str(sibling))

        ver = tmux_version()
        active_style = "#[bg=themecyan,fg=#fdf6e3]" if (ver and ver >= (3, 8)) else "#[bg=cyan,fg=white]"
        self.assertIn(" 1 [Fix ##1 #{pane_id}] ", out[5])
        self.assertNotIn("%", out[5])
        self.assertNotIn(active_style, out[5])
        self.assertIn(active_style, out[6])
        self.assertIn(" 2 ", out[6])
        self.assertNotIn("[Fix", out[6])

        self.assertEqual(out[7], "<>")
        self.assertEqual(out[8], "< EXTRA >")
        self.assertRegex(out[9], r"^ 3 \S+ $")
        idx_fg = "fg=#768d95" if (ver and ver >= (3, 8)) else "fg=colour246"
        self.assertEqual(out[10], f" #[{idx_fg}]3#[default]" + out[9][2:])
        self.assertEqual(out[11], out[9] + "Z ")
        self.assertEqual(out[12], out[9] + "ZM ")

        sf0 = out[13]
        vcs_style = "bg=#1c5466,fg=#e8eeec" if (ver and ver >= (3, 8)) else "bg=colour250,fg=black"
        self.assertIn(f"#[list=left-marker {vcs_style},bold] ‹ ", sf0)
        self.assertIn(f"#[list=right-marker {vcs_style},bold] › #[list=on default]", sf0)
        self.assertIn(out[12], sf0)

    def test_vcs_toggle_and_double_reload_idempotency(self) -> None:
        _, v_cmd = self._load_key_table("prefix")["v"]
        m = re.fullmatch(r'if-shell -F "([^"]+)" \{ ([^}]+) \} \{ ([^}]+) \}', v_cmd)
        self.assertIsNotNone(m, f"Unexpected prefix v binding: {v_cmd}")
        assert m is not None
        true_parts = [p.strip() for p in m.group(2).split(";;")]
        false_parts = [p.strip() for p in m.group(3).split(";;")]
        self.assertIn("refresh-client -S", true_parts)
        self.assertIn("refresh-client -S", false_parts)
        toggle_cmd = ["if-shell", "-F", m.group(1), true_parts[0], false_parts[0]]

        out = self._run_batch(
            [
                ["show-option", "-gv", "@status_vcs_show"],
                toggle_cmd,
                ["show-option", "-gv", "@status_vcs_show"],
                toggle_cmd,
                ["show-option", "-gv", "@status_vcs_show"],
                toggle_cmd,
                ["show-option", "-gv", "@status_vcs_show"],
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
        self.assertEqual(feats.count("alacritty:RGB:extkeys:hyperlinks:usstyle:sync"), 1)

    def test_agents_focus_hooks_and_reload_idempotency(self) -> None:
        out = self._run_batch(
            [
                ["set-option", "-g", "@agent_switcher_preview", "1"],
                ["set-option", "-g", "@vcs_popup_diff_mode", "split"],
                ["set-option", "-g", "@status_agents_show", "0"],
                ["source-file", str(self.conf)],
                ["source-file", str(self.conf)],
                ["show-option", "-gv", "@agent_switcher_preview"],
                ["show-option", "-gv", "@vcs_popup_diff_mode"],
                ["show-option", "-gv", "@status_agents_show"],
                ["split-window", "-h"],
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
        self.assertEqual(out[:5], ["1", "split", "0", "after_pane:", "after_win:"])
        hooks_lines = out[out.index("===HOOKS===") + 1 :]
        for hook_name in ("after-select-pane[90]", "after-select-window[90]", "client-session-changed[90]", "pane-focus-in[90]"):
            matches = [ln for ln in hooks_lines if ln.startswith(hook_name + " ")]
            self.assertEqual(len(matches), 1, f"Expected 1 {hook_name}: {hooks_lines}")
            self.assertIn("agent_status.sh --mark-seen", matches[0])
        for hook_name in ("after-kill-pane[90]", "pane-exited[90]"):
            matches = [ln for ln in hooks_lines if ln.startswith(hook_name + " ")]
            self.assertEqual(len(matches), 1, f"Expected 1 {hook_name}: {hooks_lines}")
            self.assertIn("agent_status.sh --refresh-chip", matches[0])

    def test_navigation_is_vim_branching(self) -> None:
        root_binds = self._load_key_table("root")
        nav = {k: shlex.split(root_binds[k][1]) for k in ("C-h", "C-j", "C-k", "C-l")}
        out = self._run_batch(
            [
                ["split-window", "-h"],
                ["split-window", "-v"],
                ["display-message", "-p", "#{pane_index}"],
                nav["C-k"],
                ["display-message", "-p", "#{pane_index}"],
                nav["C-j"],
                ["display-message", "-p", "#{pane_index}"],
                ["set-option", "-p", "-t", ".3", "@is_vim", "22222"],
                nav["C-k"],
                ["display-message", "-p", "#{pane_index}"],
                ["set-option", "-pu", "-t", ".3", "@is_vim"],
                nav["C-k"],
                ["display-message", "-p", "#{pane_index}"],
                nav["C-h"],
                ["display-message", "-p", "#{pane_index}"],
                ["set-option", "-p", "-t", ".1", "@is_vim", "12345"],
                nav["C-l"],
                ["display-message", "-p", "#{pane_index}"],
                ["set-option", "-pu", "-t", ".1", "@is_vim"],
                nav["C-l"],
                ["display-message", "-p", "#{pane_index}"],
            ]
        )
        self.assertEqual(out, ["3", "2", "3", "3", "2", "1", "1", "2"])

    def test_copy_mode_enter_exit_noop(self) -> None:
        prefix_binds = self._load_key_table("prefix")
        enter_cmd = shlex.split(prefix_binds["Up"][1])
        exit_cmd = shlex.split(prefix_binds["Down"][1])
        out = self._run_batch(
            [
                ["display-message", "-p", "#{pane_in_mode}"],
                enter_cmd,
                ["display-message", "-p", "#{pane_in_mode}"],
                exit_cmd,
                ["display-message", "-p", "#{pane_in_mode}"],
                exit_cmd,
                ["display-message", "-p", "#{pane_in_mode}"],
            ]
        )
        self.assertEqual(out, ["0", "1", "0", "0"])

    def test_tmux_conf_entry_symlink_absent_local_and_lazy_overrides(self) -> None:
        staged_no_local = self.iso.root / "staged_no_local"
        staged_no_local.mkdir()
        (staged_no_local / "core").symlink_to(TMUX_CORE_DIR)
        (staged_no_local / "scripts").symlink_to(TMUX_DIR / "scripts")
        (staged_no_local / "tmux.conf").symlink_to(TMUX_DIR / "tmux.conf")

        out_no_local = self._run_batch(
            [["show-option", "-gv", "@tmux_dir"], ["show-option", "-gv", "@agent_title_max"]],
            conf=staged_no_local / "tmux.conf",
        )
        self.assertEqual(Path(out_no_local[0]).resolve(), staged_no_local.resolve())
        self.assertEqual(out_no_local[1], "50")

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
                    "set -g @window_tab_style 'bg=blue,fg=white'",
                    "set -g @window_tab_index_fg 'fg=yellow'",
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
                ["new-window", "-d", "-n", "bg"],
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
        self.assertIn("#[range=window|2 bg=blue,fg=white]", out[6])
        self.assertIn("#[fg=yellow]2#[default] bg", out[6])

    def test_pre_3_8_fallback_styles_without_theme_conf(self) -> None:
        pre38_conf = self.iso.root / "pre38.conf"
        lines = [f"set -g @tmux_dir '{TMUX_DIR}'"]
        lines.extend(f"source-file -F '#{{@tmux_dir}}/core/{name}'" for name in CORE_CONF_ORDER[:-1])
        pre38_conf.write_text("\n".join(lines) + "\n", encoding="utf-8")

        ver = tmux_version()
        expected_msg = "bg=cyan,fg=white,fill=cyan" if (ver and ver >= (3, 7)) else "bg=cyan,fg=white"
        checks = [
            (["show-option", "-gv", "status-style"], "bg=colour240,fg=white"),
            (["show-option", "-gv", "window-status-style"], "default"),
            (["show-option", "-gv", "window-status-current-style"], "bg=cyan,fg=white,bold"),
            (["show-option", "-gv", "window-status-activity-style"], "default"),
            (["show-option", "-gv", "window-status-bell-style"], "bold"),
            (["show-option", "-gv", "@window_tab_style"], "bg=colour237,fg=white"),
            (["show-option", "-gv", "@window_tab_index_fg"], "fg=colour246"),
            (["show-option", "-gv", "@window_agent_attn_style"], "bg=colour52,fg=white"),
            (["show-option", "-gv", "@agent_chip_attn_bg"], "bg=#751f2b"),
            (["show-option", "-gv", "@agent_chip_wait_bg"], "bg=#805314"),
            (["show-option", "-gv", "@agent_chip_work_bg"], "bg=#1c5466"),
            (["show-option", "-gv", "@agent_chip_idle_bg"], "bg=#586e75"),
            (["show-option", "-gv", "@agent_chip_attn_fg"], "fg=#ffa39e,bold"),
            (["show-option", "-gv", "@agent_chip_idle_fg"], "fg=#eee8d5"),
            (["show-option", "-gv", "@quota_chip_ok_bg"], "bg=#1f7455"),
            (["show-option", "-gv", "@quota_chip_warn_bg"], "bg=#805314"),
            (["show-option", "-gv", "@quota_chip_crit_bg"], "bg=#751f2b"),
            (["show-option", "-gv", "@quota_chip_ok_fg"], "fg=#f5f2eb"),
            (["show-option", "-gv", "@quota_chip_warn_fg"], "fg=#ffd66b"),
            (["show-option", "-gv", "@quota_chip_crit_fg"], "fg=#ffa39e"),
            (["show-option", "-gv", "@pane_active_label_style"], "bg=cyan,fg=white"),
            (["show-option", "-gv", "@status_vcs_style"], "bg=colour250,fg=black"),
            (["show-option", "-gv", "message-style"], expected_msg),
            (["show-option", "-gv", "message-command-style"], expected_msg),
            (["show-option", "-gv", "popup-style"], "default"),
            (["show-option", "-gv", "menu-style"], "default"),
        ]
        out = self._run_batch([cmd for cmd, _ in checks], conf=pre38_conf)
        self.assertEqual(out, [exp for _, exp in checks])

    @requires_tmux((3, 8))
    def test_theme_3_8_modes_hooks_and_vcs_style(self) -> None:
        commands: list[list[str]] = [
            ["show-option", "-sv", "theme"],
            ["show-option", "-gv", "@theme_bg_light"],
            ["show-option", "-gv", "@theme_bg_dark"],
            ["show-option", "-gv", "status-style"],
            ["show-option", "-gv", "window-status-current-style"],
            ["set-option", "-s", "theme", "light"],
            ["display-message", "-p", "#{E:@status_vcs_style}"],
            ["display-message", "-p", "#{E:@window_tab_style}"],
            ["display-message", "-p", "#{E:@window_tab_index_fg}"],
            ["display-message", "-p", "#{E:@window_agent_attn_style}"],
            ["set-option", "-s", "theme", "dark"],
            ["display-message", "-p", "#{E:@status_vcs_style}"],
            ["display-message", "-p", "#{E:@window_tab_style}"],
            ["display-message", "-p", "#{E:@window_tab_index_fg}"],
            ["display-message", "-p", "#{E:@window_agent_attn_style}"],
            ["set-option", "-s", "theme", "detect"],
            ["display-message", "-p", "#{E:@status_vcs_style}"],
            ["display-message", "-p", "#{E:@window_tab_style}"],
            ["show-hooks", "-g"],
        ]
        out = self._run_batch(commands)
        self.assertEqual(
            out[:15],
            [
                "detect",
                "#fdf6e3",
                "#002b36",
                "bg=themedarkgrey,fg=default",
                "bg=themecyan,fg=#fdf6e3,bold",
                "bg=#b8cbd0,fg=#193038",
                "bg=#dcd3bb,fg=#475c63",
                "fg=#6d7f83",
                "bg=#f0cac7,fg=#5c161d",
                "bg=#1c5466,fg=#e8eeec",
                "bg=#114654,fg=#a2b0b1",
                "fg=#768d95",
                "bg=#522029,fg=#fdf6e3",
                "bg=#1c5466,fg=#e8eeec",
                "bg=#114654,fg=#a2b0b1",
            ],
        )
        hook_lines = out[15:]
        for mode in ("light", "dark"):
            hook_name = f"client-{mode}-theme"
            matches = [ln for ln in hook_lines if ln.startswith((f"{hook_name} ", f"{hook_name}["))]
            self.assertEqual(len(matches), 1, f"Expected 1 {hook_name} hook: {hook_lines}")
            self.assertIn(f"scripts/theme_ping.sh {mode}", matches[0])

    @requires_tmux((3, 8))
    def test_window_agent_state_tab_rendering_and_bell_subsumption(self) -> None:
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
                ["set-option", "-s", "theme", "dark"],
                ["display-message", "-p", "-t", ":6", "BELL:#{window_bell_flag}"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                ["set-option", "-s", "theme", "light"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                ["set-option", "-w", "-t", ":6", "@window_agent_state", "idle"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                ["set-option", "-w", "-t", ":6", "@window_agent_state", "waiting"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                ["set-option", "-w", "-t", ":1", "@window_agent_state", "idle"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                ["set-option", "-w", "-t", ":1", "@window_agent_state", "needs_attention"],
                ["display-message", "-p", "#{E:status-format[0]}"],
            ]
        )
        self.assertEqual(out[0], "BELL:1")
        dark_sf0, light_sf0, idle_bell_sf0, subsumed_sf0, active_idle_sf0, active_attn_sf0 = out[1:7]

        def tab_slice(sf0: str, idx: int) -> str:
            marker = f"#[range=window|{idx} "
            start = sf0.index(marker)
            end = sf0.index("#[norange", start)
            return sf0[start:end]

        # Dark theme: neutral pill + muted index on :3/:4/:5/:6, rose tint + unified index on :2,
        # bold active cyan on :1, distinct retuned glyphs, bell bold + '!' on :6 without clobbering fg
        self.assertIn("bg=themecyan,fg=#fdf6e3,bold", tab_slice(dark_sf0, 1))
        self.assertNotIn("#[fg=#768d95]", tab_slice(dark_sf0, 1))
        self.assertIn("bg=#522029,fg=#fdf6e3", tab_slice(dark_sf0, 2))
        self.assertNotIn("#[fg=#768d95]", tab_slice(dark_sf0, 2))
        self.assertIn(" 2 attn ", tab_slice(dark_sf0, 2))
        self.assertIn("●", tab_slice(dark_sf0, 2))
        self.assertIn("bg=#114654,fg=#a2b0b1", tab_slice(dark_sf0, 3))
        self.assertIn("#[fg=#768d95]3#[default] wait", tab_slice(dark_sf0, 3))
        self.assertIn("#[fg=#e0a938]◉#[default]", tab_slice(dark_sf0, 3))
        self.assertNotIn("bg=#522029", tab_slice(dark_sf0, 3))
        self.assertIn("bg=#114654,fg=#a2b0b1", tab_slice(dark_sf0, 4))
        self.assertIn("#[fg=#39b5ac]◐#[default]", tab_slice(dark_sf0, 4))
        self.assertIn("bg=#114654,fg=#a2b0b1", tab_slice(dark_sf0, 5))
        self.assertIn("#[fg=#768d95]○#[default]", tab_slice(dark_sf0, 5))
        self.assertIn("bg=#114654,fg=#a2b0b1 bold", tab_slice(dark_sf0, 6))
        self.assertIn("#[fg=#f07d86,bold]!#[default]", tab_slice(dark_sf0, 6))

        # Light theme switches neutral pills, muted index, glyphs, and rose tint
        self.assertIn("bg=#f0cac7,fg=#5c161d", tab_slice(light_sf0, 2))
        self.assertNotIn("#[fg=#6d7f83]", tab_slice(light_sf0, 2))
        self.assertIn("bg=#dcd3bb,fg=#475c63", tab_slice(light_sf0, 3))
        self.assertIn("#[fg=#6d7f83]3#[default] wait", tab_slice(light_sf0, 3))
        self.assertIn("#[fg=#945e00]◉#[default]", tab_slice(light_sf0, 3))
        self.assertIn("#[fg=#17736b]◐#[default]", tab_slice(light_sf0, 4))
        self.assertIn("#[fg=#6d7f83]○#[default]", tab_slice(light_sf0, 5))
        self.assertIn("bg=#dcd3bb,fg=#475c63 bold", tab_slice(light_sf0, 6))
        self.assertIn("#[fg=#b82328,bold]!#[default]", tab_slice(light_sf0, 6))

        # Idle + BEL keeps '!'; active waiting subsumes raw BEL '!' and bell bold
        self.assertIn("!", tab_slice(idle_bell_sf0, 6))
        self.assertIn("◉", tab_slice(subsumed_sf0, 6))
        self.assertNotIn("!", tab_slice(subsumed_sf0, 6))
        self.assertNotIn(" bold", tab_slice(subsumed_sf0, 6))

        # Active window retains bold cyan bg even on needs_attention, without #[nobold]
        self.assertIn("bg=themecyan,fg=#fdf6e3,bold", tab_slice(active_idle_sf0, 1))
        self.assertIn("○", tab_slice(active_idle_sf0, 1))
        self.assertIn("bg=themecyan,fg=#fdf6e3,bold", tab_slice(active_attn_sf0, 1))
        self.assertNotIn("bg=#f0cac7", tab_slice(active_attn_sf0, 1))
        self.assertNotIn("#[nobold]", tab_slice(active_attn_sf0, 1))
        self.assertIn("●", tab_slice(active_attn_sf0, 1))

    @requires_tmux((3, 8))
    def test_agent_status_chip_theme_expansion_in_status_right(self) -> None:
        all_states_chip = (
            "#[default]#[range=user|agents]#[#{E:@agent_chip_attn_bg}]"
            "#[#{E:@agent_chip_attn_fg}] ● 1 #[nobold]"
            "#[#{E:@agent_chip_wait_fg}] ◉ 2 "
            "#[#{E:@agent_chip_work_fg}] ◐ 1 "
            "#[#{E:@agent_chip_idle_fg}] ○ 1 "
            "#[default]#[range=right]"
        )
        out = self._run_batch(
            [
                ["set-option", "-g", "@agent_status_chip", all_states_chip],
                ["set-option", "-s", "theme", "dark"],
                ["display-message", "-p", "#{T:status-right}"],
                ["display-message", "-p", "#{E:@agent_chip_wait_bg}|#{E:@agent_chip_work_bg}|#{E:@agent_chip_idle_bg}"],
                ["set-option", "-s", "theme", "light"],
                ["display-message", "-p", "#{T:status-right}"],
                ["display-message", "-p", "#{E:@agent_chip_wait_bg}|#{E:@agent_chip_work_bg}|#{E:@agent_chip_idle_bg}"],
            ]
        )
        dark_sr, dark_bgs, light_sr, light_bgs = out
        self.assertIn("#[range=user|agents]#[bg=#751f2b]", dark_sr)
        self.assertIn("#[fg=#ffa39e,bold] ● 1 #[nobold]", dark_sr)
        self.assertIn("#[fg=#ffd66b] ◉ 2 ", dark_sr)
        self.assertIn("#[fg=#8ce0d8] ◐ 1 ", dark_sr)
        self.assertIn("#[fg=#eee8d5] ○ 1 ", dark_sr)
        self.assertEqual(dark_bgs, "bg=#805314|bg=#1c5466|bg=#586e75")

        self.assertIn("#[range=user|agents]#[bg=#f0cac7]", light_sr)
        self.assertIn("#[fg=#a81c22,bold] ● 1 #[nobold]", light_sr)
        self.assertIn("#[fg=#7f4e00] ◉ 2 ", light_sr)
        self.assertIn("#[fg=#0e665e] ◐ 1 ", light_sr)
        self.assertIn("#[fg=#3d5259] ○ 1 ", light_sr)
        self.assertEqual(light_bgs, "bg=#ebd39c|bg=#bddad6|bg=#cfc7b2")

    @requires_tmux((3, 8))
    def test_quota_chip_theme_expansion_from_shell_output_in_status_right(self) -> None:
        emit_sh = self.iso.root / "emit_quota.sh"
        emit_sh.write_text(
            '#!/bin/sh\n'
            'printf "#[default]#[#{E:@quota_chip_crit_bg}]#[#{E:@quota_chip_ok_fg}] AGY:'
            '#[#{E:@quota_chip_crit_fg}] 3P 18%% #[#{E:@quota_chip_warn_fg}] MID 42%% '
            '#[#{E:@quota_chip_ok_fg}] GEM 84%% #[default]\\n"\n',
            encoding="utf-8",
        )
        emit_sh.chmod(0o755)
        out = self._run_batch(
            [
                ["set-option", "-g", "@status_extra", f"#(sh {emit_sh})"],
                ["set-option", "-s", "theme", "dark"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                ["run-shell", "sleep 0.2"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                ["display-message", "-p", "#{E:@quota_chip_ok_bg}|#{E:@quota_chip_warn_bg}"],
                ["set-option", "-s", "theme", "light"],
                ["display-message", "-p", "#{E:status-format[0]}"],
                ["display-message", "-p", "#{E:@quota_chip_ok_bg}|#{E:@quota_chip_warn_bg}"],
            ]
        )
        dark_sf, dark_bgs, light_sf, light_bgs = out[1], out[2], out[3], out[4]
        self.assertIn("#[bg=#751f2b]#[fg=#f5f2eb] AGY:#[fg=#ffa39e] 3P 18% #[fg=#ffd66b] MID 42% #[fg=#f5f2eb] GEM 84% #[default]", dark_sf)
        self.assertEqual(dark_bgs, "bg=#1f7455|bg=#805314")
        self.assertIn("#[bg=#f0cac7]#[fg=#354a51] AGY:#[fg=#a81c22] 3P 18% #[fg=#7f4e00] MID 42% #[fg=#354a51] GEM 84% #[default]", light_sf)
        self.assertEqual(light_bgs, "bg=#c1dcc3|bg=#ebd39c")


@requires_tmux_server((3, 8))
class TestCoreConfigMultiClientServer(TmuxIsoTestCase):
    """Tier-2 persistent server tests requiring AF_UNIX connect (run-shell -> tmux)."""

    iso_prefix = "tmux_srv_"

    def setUp(self) -> None:
        super().setUp()
        self.conf = make_core_only_conf(self.iso.root)

    def test_theme_state_file_bootstrap_smoke(self) -> None:
        state_file = self.iso.state / "theme"
        for content, expected in ((None, "detect"), ("solarized-light \r\n", "light")):
            with self.subTest(expected=expected):
                if state_file.exists():
                    state_file.unlink()
                if content is not None:
                    state_file.write_text(content, encoding="utf-8")
                with TmuxServer(self.conf, env=self.iso.base_env()) as srv:
                    self.assertEqual(srv.display("#{theme}"), expected)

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
