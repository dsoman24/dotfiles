"""Unit and live-tmux tests for tmux.conf and core/*.conf."""

from __future__ import annotations

import os
import re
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
)

ALL_CORE_FILES = [TMUX_DIR / "tmux.conf", *(TMUX_CORE_DIR / name for name in CORE_CONF_ORDER)]


def _active_lines(path: Path) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for idx, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        out.append((idx, stripped))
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
        idx_agents = next(i for i, ln in enumerate(lines) if "scripts/status_agents.sh" in ln)
        self.assertLess(idx_theme, idx_layers)
        self.assertLess(idx_layers, idx_local)
        self.assertLess(idx_local, idx_listeners)
        self.assertLess(idx_local, idx_agents)
        self.assertIn("-qF", lines[idx_local])
        self.assertIn("run-shell -b", lines[idx_listeners])
        self.assertIn("run-shell -b", lines[idx_agents])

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
        self.assertIn("set -gu 'status-format[0]'", text)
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
        self.assertIn("client-light-theme 'run-shell -b", text)
        self.assertIn("client-dark-theme 'run-shell -b", text)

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
        self.assertIn("$(tmux show -gv @tmux_dir)/scripts/vcs_popup.sh", vcs)
        self.assertIn("\nbind v if -F ", vcs)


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
            ["show-option", "-gv", "status-interval"],
            ["show-option", "-gv", "status-right-length"],
            ["show-window-option", "-gv", "pane-border-status"],
            ["show-option", "-gv", "@status_vcs_show"],
            ["show-option", "-gv", "@agent_title_max"],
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
            "15",
            "150",
            "top",
            "0",
            "50",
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
        prefix_lines = out[:i_root]
        root_lines = out[i_root + 1 : i_copy]
        copy_lines = out[i_copy + 1 :]

        def find_binding(lines: list[str], key: str) -> str | None:
            pat = re.compile(r"^bind-key\s+(?:-r\s+)?-T\s+\S+\s+(\S+)\s+")
            for ln in lines:
                m = pat.match(ln)
                if m and m.group(1) == key:
                    return ln
            return None

        # Unbound defaults
        self.assertIsNone(find_binding(prefix_lines, "C-b"))
        self.assertIsNone(find_binding(prefix_lines, '"'))
        self.assertIsNone(find_binding(prefix_lines, "%"))

        # Non-repeatable prefix keys
        for key, substr in (
            ("n", "next-window"),
            ("p", "previous-window"),
            ("o", "swap-pane -D"),
            ("v", "@status_vcs_show"),
            ("g", "display-popup"),
            ("r", "source-file"),
        ):
            ln = find_binding(prefix_lines, key)
            self.assertIsNotNone(ln, f"missing prefix {key}")
            assert ln is not None
            self.assertIn(substr, ln)
            self.assertNotIn(" -r ", ln, f"prefix {key} must NOT be repeatable: {ln}")

        # Repeatable prefix keys
        for key in ("H", "J", "K", "L", "Right", "Left", "<", ">"):
            ln = find_binding(prefix_lines, key)
            self.assertIsNotNone(ln, f"missing prefix -r {key}")
            assert ln is not None
            self.assertIn(" -r ", ln, f"prefix {key} must be repeatable: {ln}")

        # Root bindings
        for key in ("M-Tab", "C-h", "C-j", "C-k", "C-l", "WheelUpPane", "WheelDownPane"):
            self.assertIsNotNone(find_binding(root_lines, key), f"missing root {key}")

        # Copy-mode-vi bindings
        v_ln = find_binding(copy_lines, "v")
        cv_ln = find_binding(copy_lines, "C-v")
        y_ln = find_binding(copy_lines, "y")
        drag_ln = find_binding(copy_lines, "MouseDragEnd1Pane")
        self.assertIsNotNone(v_ln)
        self.assertIsNotNone(cv_ln)
        self.assertIsNotNone(y_ln)
        self.assertIsNotNone(drag_ln)
        assert v_ln and cv_ln and y_ln and drag_ln
        self.assertIn("begin-selection", v_ln)
        self.assertIn("rectangle-toggle", cv_ln)
        self.assertIn("copy-selection-and-cancel", y_ln)
        self.assertIn("copy-selection", drag_ln)
        self.assertNotIn("copy-selection-and-cancel", drag_ln)

    def test_format_expansions_path_display_panes_and_status(self) -> None:
        sub = self.iso.home / "proj" / "o'brien dir"
        sub.mkdir(parents=True)
        sibling = self.iso.root / "home2" / "other"
        sibling.mkdir(parents=True)

        out = self._run_batch(
            [
                # Pane in $HOME
                ["display-message", "-p", "#{E:@path_display}"],
                # Window in subdir under $HOME with space & quote
                ["new-window", "-c", str(sub)],
                ["display-message", "-p", "#{E:@path_display}"],
                ["display-message", "-p", "#{E:@window_name}"],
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
                # window-status formats
                ["display-message", "-p", "#{T:window-status-current-format}"],
                ["display-message", "-p", "#{T:window-status-format}"],
                ["resize-pane", "-Z"],
                ["display-message", "-p", "#{T:window-status-current-format}"],
            ]
        )
        self.assertEqual(out[0], "~")
        self.assertEqual(out[1], "~/proj/o'brien dir")
        self.assertEqual(out[2], "o'brien dir")
        self.assertEqual(out[3], str(sibling))
        # Inactive pane .1 keeps @agent_label literal before format_draw()
        # (neither expanding #{pane_id} nor prematurely unescaping ##).
        self.assertIn(" 1 [Fix ##1 #{pane_id}] ", out[4])
        self.assertNotIn("%", out[4])
        # Active pane .2 has active label style and no label
        self.assertIn(" 2 ", out[5])
        self.assertNotIn("[Fix", out[5])
        # status-right empty vs @status_extra
        self.assertEqual(out[6], "<>")
        self.assertEqual(out[7], "< EXTRA >")
        # window-status +/- and Z zoom flag
        self.assertTrue(out[8].endswith("+ "), out[8])
        self.assertTrue(out[9].endswith("- "), out[9])
        self.assertIn("Z+ ", out[10])

    def test_vcs_toggle_and_double_reload_idempotency(self) -> None:
        toggle_cmd = [
            "if-shell",
            "-F",
            "#{==:#{@status_vcs_show},1}",
            "set -g @status_vcs_show 0",
            "set -g @status_vcs_show 1",
        ]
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

    def test_navigation_is_vim_branching(self) -> None:
        nav_left = ["if-shell", "-F", "#{@is_vim}", "send-keys C-h", "select-pane -L"]
        nav_right = ["if-shell", "-F", "#{@is_vim}", "send-keys C-l", "select-pane -R"]
        out = self._run_batch(
            [
                ["split-window", "-h"],  # creates pane 2 on right (active)
                ["display-message", "-p", "#{pane_index}"],
                nav_left,  # moves to pane 1
                ["display-message", "-p", "#{pane_index}"],
                # Mark pane 1 as running vim -> C-l stays in pane 1
                ["set-option", "-p", "-t", ".1", "@is_vim", "12345"],
                nav_right,
                ["display-message", "-p", "#{pane_index}"],
                # Clear @is_vim -> C-l moves back to pane 2
                ["set-option", "-pu", "-t", ".1", "@is_vim"],
                nav_right,
                ["display-message", "-p", "#{pane_index}"],
            ]
        )
        self.assertEqual(out, ["2", "1", "1", "2"])

    def test_copy_mode_enter_exit_noop(self) -> None:
        out = self._run_batch(
            [
                ["display-message", "-p", "#{pane_in_mode}"],
                ["copy-mode"],
                ["display-message", "-p", "#{pane_in_mode}"],
                ["if-shell", "-F", "#{pane_in_mode}", "send-keys -X cancel"],
                ["display-message", "-p", "#{pane_in_mode}"],
                # Second Down outside copy mode is a clean no-op
                ["if-shell", "-F", "#{pane_in_mode}", "send-keys -X cancel"],
                ["display-message", "-p", "#{pane_in_mode}"],
            ]
        )
        self.assertEqual(out, ["0", "1", "0", "0"])

    def test_tmux_conf_entry_symlink_and_local_conf(self) -> None:
        # Stage a mini tmux config dir with a symlinked core/ and local.conf override
        staged = self.iso.root / "staged_tmux"
        staged.mkdir()
        (staged / "core").symlink_to(TMUX_CORE_DIR)
        (staged / "scripts").symlink_to(TMUX_DIR / "scripts")
        (staged / "tmux.conf").symlink_to(TMUX_DIR / "tmux.conf")
        (staged / "local.conf").write_text("set -g @agent_title_max 77\n", encoding="utf-8")

        out = self._run_batch(
            [
                ["show-option", "-gv", "@tmux_dir"],
                ["show-option", "-gv", "@agent_title_max"],
            ],
            conf=staged / "tmux.conf",
        )
        self.assertEqual(Path(out[0]).resolve(), staged.resolve())
        self.assertEqual(out[1], "77")

    @requires_tmux((3, 8))
    def test_theme_3_8_palette_styles_hooks_and_vcs_style(self) -> None:
        out = self._run_batch(
            [
                ["show-option", "-sv", "dark-theme-black"],
                ["show-option", "-sv", "light-theme-white"],
                ["show-option", "-gv", "@theme_bg_light"],
                ["show-option", "-gv", "@theme_bg_dark"],
                ["show-option", "-gv", "status-style"],
                ["show-option", "-gv", "message-style"],
                ["show-option", "-gv", "pane-active-border-style"],
                ["show-option", "-gv", "popup-border-style"],
                ["set-option", "-s", "theme", "light"],
                ["display-message", "-p", "#{E:@status_vcs_style}"],
                ["set-option", "-s", "theme", "dark"],
                ["display-message", "-p", "#{E:@status_vcs_style}"],
                ["set-option", "-s", "theme", "detect"],
                ["display-message", "-p", "#{E:@status_vcs_style}"],
                ["show-hooks", "-g"],
            ]
        )
        self.assertEqual(out[0], "#002b36")
        self.assertEqual(out[1], "#fdf6e3")
        self.assertEqual(out[2], "#fdf6e3")
        self.assertEqual(out[3], "#002b36")
        self.assertEqual(out[4], "bg=themedarkgrey,fg=default")
        self.assertEqual(out[5], "bg=themecyan,fg=#fdf6e3,fill=themecyan")
        self.assertEqual(out[6], "fg=themecyan")
        self.assertEqual(out[7], "fg=themecyan")
        self.assertEqual(out[8], "bg=#b8cbd0,fg=#193038")
        self.assertEqual(out[9], "bg=#1c5466,fg=#e8eeec")
        self.assertEqual(out[10], "bg=#1c5466,fg=#e8eeec")
        hooks = "\n".join(out[11:])
        self.assertIn("client-light-theme", hooks)
        self.assertIn("client-dark-theme", hooks)
        self.assertIn("theme_ping.sh light", hooks)
        self.assertIn("theme_ping.sh dark", hooks)
        self.assertIn("run-shell -b", hooks)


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
            ("invalid", "gruvbox\n", "detect"),
            ("light_no_nl", "solarized-light", "light"),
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
        (staged / "beta" / "init.conf").write_text("set -g @layer_beta 1\n", encoding="utf-8")

        env = self.iso.base_env({"TMUX_DISABLE_LAYERS": "alpha"})
        with TmuxServer(staged / "tmux.conf", env=env) as srv:
            self.assertEqual(srv.display("#{@layer_alpha}"), "")
            self.assertEqual(srv.display("#{@layer_beta}"), "1")


if __name__ == "__main__":
    unittest.main()
