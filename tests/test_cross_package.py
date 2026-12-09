"""Cross-package contract and integration tests across alacritty, nvim, tmux, and zsh."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.alacritty.helpers import AlacrittyHarness, REAL_THEMES_DIR, requires_tomllib, tomllib
from tests.common import (
    IsolatedEnv,
    TMUX_CORE_DIR,
    TMUX_DIR,
    TMUX_SCRIPTS_DIR,
    ZSH_CONFIG_DIR,
    wait_for,
)
from tests.nvim.helpers import NvimRunner, requires_nvim
from tests.tmux.helpers import make_core_only_conf, requires_tmux, tmux_batch
from tests.zsh.helpers import ZshHarness, requires_pty, requires_zsh

THEME_CONF = TMUX_CORE_DIR / "theme.conf"
THEME_OSC11_SH = TMUX_SCRIPTS_DIR / "theme_osc11.sh"
THEME_PING_SH = TMUX_SCRIPTS_DIR / "theme_ping.sh"
THEME_LISTENERS_SH = TMUX_SCRIPTS_DIR / "theme_listeners.sh"
LAYERS_SH = TMUX_SCRIPTS_DIR / "layers.sh"
ZSH_THEME_COMPLETION = ZSH_CONFIG_DIR / "theme.zsh"
ZSH_TMUX_ATTACH = ZSH_CONFIG_DIR / "tmux.zsh"


def _extract_theme_conf_bootstrap_cmd() -> str:
    """Extract the exact single-quoted run-shell command from tmux/core/theme.conf."""
    for line in THEME_CONF.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith("run-shell '") and s.endswith("'"):
            return s[len("run-shell '") : -1]
    raise AssertionError(f"Could not find run-shell bootstrap snippet in {THEME_CONF}")


class TestThemePropagationSeam(unittest.TestCase):
    """End-to-end theme propagation, whitespace/suffix parity, palette/OSC11, and completion parity."""

    def setUp(self) -> None:
        self.h = AlacrittyHarness(prefix="cross_theme_")
        self.iso = self.h.iso

    def tearDown(self) -> None:
        self.h.cleanup()

    def test_alacritty_theme_chains_to_real_tmux_listeners_and_agent_hooks(self) -> None:
        """alacritty/theme -> real tmux/theme_listeners.sh -> real agy_theme.sh & claude_theme.sh."""
        self.h.stage_themes()
        agy_dir = self.iso.root / "agy_cfg"
        agy_dir.mkdir()
        (agy_dir / "settings.json").write_text(json.dumps({"existing": 1}) + "\n", encoding="utf-8")

        claude_dir = self.iso.root / "claude_cfg"
        claude_dir.mkdir()
        (claude_dir / "settings.json").write_text(json.dumps({"other": True}) + "\n", encoding="utf-8")

        adapters = f" {TMUX_DIR / 'agents' / 'agy.sh'} {TMUX_DIR / 'agents' / 'claude.sh'}\n"
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["set", "-s", "theme"], "stdout": "", "rc": 0},
                {"exact": ["show", "-gv", "@tmux_dir"], "stdout": f"{TMUX_DIR}\n", "rc": 0},
                {"exact": ["show", "-gv", "@agent_adapters"], "stdout": adapters, "rc": 0},
                {"exact": ["show", "-gv", "@theme_listeners"], "stdout": "\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        env_extra = {
            "AGY_CONFIG_DIR": str(agy_dir),
            "CLAUDE_CONFIG_DIR": str(claude_dir),
        }

        # Switch to solarized-light
        r1 = self.h.run_theme(["solarized-light"], extra_env=env_extra)
        self.assertEqual(r1.returncode, 0, msg=r1.stderr)

        agy_settings = agy_dir / "settings.json"
        claude_theme = claude_dir / "themes" / "terminal.json"
        claude_settings = claude_dir / "settings.json"

        def both_light() -> bool:
            if not claude_theme.is_file():
                return False
            try:
                a = json.loads(agy_settings.read_text(encoding="utf-8"))
                c = json.loads(claude_theme.read_text(encoding="utf-8"))
                cs = json.loads(claude_settings.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return False
            return (
                a.get("colorScheme") == "solarized light"
                and a.get("existing") == 1
                and c.get("base") == "light"
                and cs.get("theme") == "custom:terminal"
                and cs.get("other") is True
            )

        self.assertTrue(wait_for(both_light, timeout=5.0), "Background listeners did not apply light theme")

        # Toggle to solarized-dark
        r2 = self.h.run_theme(["toggle"], extra_env=env_extra)
        self.assertEqual(r2.returncode, 0, msg=r2.stderr)

        def both_dark() -> bool:
            try:
                a = json.loads(agy_settings.read_text(encoding="utf-8"))
                c = json.loads(claude_theme.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return False
            return a.get("colorScheme") == "solarized dark" and c.get("base") == "dark"

        self.assertTrue(wait_for(both_dark, timeout=5.0), "Background listeners did not toggle to dark theme")

        # Wait for detached theme listeners (e.g., claude_theme.sh's trailing python3
        # settings.json check) to release their advisory locks before tearDown rmtree.
        lock_dir = self.iso.state / "tmux-locks"

        def listeners_idle() -> bool:
            if not lock_dir.is_dir():
                return True
            for lf in lock_dir.glob("*.lock"):
                try:
                    with lf.open("rb") as fh:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except BlockingIOError:
                    return False
                except OSError:
                    continue
            return True

        self.assertTrue(wait_for(listeners_idle, timeout=5.0), "Background listeners did not release locks")

    @requires_nvim((0, 11))
    def test_tmux_theme_ping_triggers_live_nvim_fs_event_watcher(self) -> None:
        """Real tmux/scripts/theme_ping.sh writing state/tmux-theme wakes nvim core/theme.lua."""
        with IsolatedEnv(prefix="cross_ping_") as iso:
            runner = NvimRunner(iso)
            client_theme_file = iso.root / "fake_client_theme"
            client_theme_file.write_text("dark\n", encoding="utf-8")

            # Stateful tmux shim: display-message reads current fake_client_theme; listeners empty.
            iso.add_script_shim(
                "tmux",
                f"""#!/bin/sh
case "$1" in
  display-message) cat "{client_theme_file}" ;;
  show) printf '\\n' ;;
  list-clients) cat "{client_theme_file}" ;;
  *) exit 0 ;;
esac
""",
            )

            res = runner.run_lua(
                f"""
                require("core.theme")
                local init_bg = vim.o.background

                -- Update tmux's reported client_theme to light and invoke real theme_ping.sh
                local f = assert(io.open({str(client_theme_file)!r}, "w"))
                f:write("light\\n")
                f:close()

                local ping = vim.system({{ "bash", {str(THEME_PING_SH)!r}, "light" }}, {{ text = true }}):wait()
                local switched = _T.wait(function() return vim.o.background == "light" end, 3000)

                local w = _G.core_theme_watcher
                if w and not w:is_closing() then w:close() end
                return {{
                  init_bg = init_bg,
                  ping_code = ping.code,
                  switched = switched,
                  final_bg = vim.o.background,
                }}
                """,
                mode="script",
                extra_env={"TMUX": "/tmp/fake,1,0"},
            )
            self.assertTrue(res.ok, msg=f"error={res.error}\nstderr={res.stderr}")
            self.assertEqual(res.data["init_bg"], "dark")
            self.assertEqual(res.data["ping_code"], 0)
            self.assertTrue(res.data["switched"])
            self.assertEqual(res.data["final_bg"], "light")
            self.assertEqual((iso.state / "tmux-theme").read_text(encoding="utf-8").strip(), "light")

    @requires_nvim((0, 11))
    def test_state_file_whitespace_crlf_and_suffix_parity_across_all_four_consumers(self) -> None:
        """All 4 theme consumers (alacritty, nvim, tmux theme.conf, tmux theme_listeners) agree."""
        bootstrap_cmd = _extract_theme_conf_bootstrap_cmd()
        nvim_iso = IsolatedEnv(prefix="cross_state_nvim_")
        self.addCleanup(nvim_iso.cleanup)
        runner = NvimRunner(nvim_iso)

        cases = (
            ("solarized-light \r\n", "light", "light"),
            ("  daylight\t\r\n", "light", "light"),
            ("solarized-dark \r\n", "dark", "dark"),
            ("   \t\r\n", None, None),
        )
        for raw_payload, expected_bg, expected_tmux_set in cases:
            with self.subTest(payload=raw_payload):
                with AlacrittyHarness(prefix="cross_parity_") as ah:
                    ah.stage_themes(extra_themes={"daylight": "[colors.primary]\nbackground = '#fdf6e3'\n"})
                    iso = ah.iso
                    (iso.state / "theme").write_text(raw_payload, encoding="utf-8")

                    # 1. Alacritty theme current() + bg dispatch when selecting that trimmed theme
                    r_cur = ah.run_theme()
                    self.assertEqual(r_cur.returncode, 0, msg=r_cur.stderr)
                    cur_name = r_cur.stdout.strip()
                    if expected_bg is not None:
                        self.assertEqual(cur_name, raw_payload.strip())
                        ah.install_tmux_shim(set_rc=0)
                        r_sw = ah.run_theme([cur_name])
                        self.assertEqual(r_sw.returncode, 0, msg=r_sw.stderr)
                        set_calls = [c["argv"] for c in iso.read_calls("tmux") if c["argv"][:3] == ["set", "-s", "theme"]]
                        self.assertEqual(set_calls, [["set", "-s", "theme", expected_bg]])
                    else:
                        # Whitespace-only falls back to default solarized-dark
                        self.assertEqual(cur_name, "solarized-dark")

                    # 2. tmux/core/theme.conf:82 run-shell bootstrap snippet
                    iso.clear_calls()
                    iso.add_dispatcher("tmux", default={"stdout": "", "rc": 0})
                    r_tc = subprocess.run(
                        ["/bin/sh", "-c", bootstrap_cmd],
                        env=iso.base_env(),
                        capture_output=True,
                        text=True,
                        timeout=10.0,
                    )
                    self.assertEqual(r_tc.returncode, 0, msg=r_tc.stderr)
                    tc_calls = [c["argv"] for c in iso.read_calls("tmux")]
                    if expected_tmux_set is not None:
                        self.assertEqual(tc_calls, [["set", "-s", "theme", expected_tmux_set]])
                    else:
                        self.assertEqual(tc_calls, [])

                    # 3. tmux/scripts/theme_listeners.sh current_theme()
                    listener_out = iso.root / "listener.out"
                    listener = iso.root / "rec_theme.sh"
                    listener.write_text(
                        f'#!/usr/bin/env bash\nprintf "%s\\n" "$1" > "{listener_out}"\n',
                        encoding="utf-8",
                    )
                    listener.chmod(0o755)
                    # Put "light" in tmux-theme so whitespace-only fallthrough resolves distinctly to "light"
                    (iso.state / "tmux-theme").write_text("light\n", encoding="utf-8")
                    iso.add_dispatcher(
                        "tmux",
                        rules=[
                            {"exact": ["show", "-gv", "@agent_adapters"], "stdout": "\n", "rc": 0},
                            {"exact": ["show", "-gv", "@theme_listeners"], "stdout": f" {listener}\n", "rc": 0},
                            {"prefix": ["list-clients"], "stdout": "\n", "rc": 0},
                        ],
                        default={"stdout": "", "rc": 0},
                    )
                    r_tl = iso.run_bash(THEME_LISTENERS_SH)
                    self.assertEqual(r_tl.returncode, 0, msg=r_tl.stderr)
                    self.assertTrue(wait_for(listener_out.is_file, timeout=3.0))
                    tl_bg = listener_out.read_text(encoding="utf-8").strip()
                    self.assertEqual(tl_bg, expected_bg if expected_bg is not None else "light")

                    # 4. nvim core/theme.lua
                    (runner.iso.state / "theme").write_text(raw_payload, encoding="utf-8")
                    res = runner.run_lua(
                        """
                        vim.o.background = "dark"
                        package.loaded["core.theme"] = nil
                        local t = require("core.theme")
                        -- Seed opposite bg to detect whether sync applied vs fell through
                        vim.o.background = "light"
                        t.sync()
                        local after_from_light = vim.o.background
                        vim.o.background = "dark"
                        t.sync()
                        local after_from_dark = vim.o.background
                        return { from_light = after_from_light, from_dark = after_from_dark }
                        """,
                    )
                    self.assertTrue(res.ok, msg=res.error)
                    if expected_bg is not None:
                        self.assertEqual(res.data["from_light"], expected_bg)
                        self.assertEqual(res.data["from_dark"], expected_bg)
                    else:
                        # Whitespace-only ignored -> neither background forced
                        self.assertEqual(res.data["from_light"], "light")
                        self.assertEqual(res.data["from_dark"], "dark")

    @requires_tomllib
    @requires_nvim((0, 11))
    def test_solarized_palette_parity_and_osc11_output_parsed_by_nvim(self) -> None:
        """Alacritty TOML palettes match tmux/core/theme.conf, and theme_osc11.sh bytes parse in nvim."""
        assert tomllib is not None
        dark_toml = tomllib.loads((REAL_THEMES_DIR / "solarized-dark.toml").read_text(encoding="utf-8"))
        light_toml = tomllib.loads((REAL_THEMES_DIR / "solarized-light.toml").read_text(encoding="utf-8"))
        theme_conf_text = THEME_CONF.read_text(encoding="utf-8")

        def conf_opt(name: str) -> str:
            m = re.search(rf"^set\s+-[a-z]*\s+{re.escape(name)}\s+'([^']+)'", theme_conf_text, re.M)
            self.assertIsNotNone(m, f"Missing {name} in {THEME_CONF}")
            assert m is not None
            return m.group(1).lower()

        # Primary backgrounds, greys, & core Solarized accent colors match Alacritty TOML palettes
        self.assertEqual(conf_opt("@theme_bg_dark"), dark_toml["colors"]["primary"]["background"].lower())
        self.assertEqual(conf_opt("@theme_bg_light"), light_toml["colors"]["primary"]["background"].lower())
        self.assertEqual(conf_opt("dark-theme-black"), dark_toml["colors"]["primary"]["background"].lower())
        self.assertEqual(conf_opt("dark-theme-dark-grey"), dark_toml["colors"]["normal"]["black"].lower())
        self.assertEqual(conf_opt("dark-theme-white"), dark_toml["colors"]["normal"]["white"].lower())
        self.assertEqual(conf_opt("light-theme-white"), light_toml["colors"]["primary"]["background"].lower())
        self.assertEqual(conf_opt("light-theme-black"), light_toml["colors"]["normal"]["black"].lower())
        self.assertEqual(conf_opt("light-theme-dark-grey"), light_toml["colors"]["normal"]["white"].lower())
        for color in ("red", "green", "yellow", "blue", "magenta", "cyan"):
            self.assertEqual(conf_opt(f"dark-theme-{color}"), dark_toml["colors"]["normal"][color].lower())
            self.assertEqual(conf_opt(f"light-theme-{color}"), light_toml["colors"]["normal"][color].lower())

        # Capture exact OSC 11 escape sequences emitted by real theme_osc11.sh
        emitted: dict[str, str] = {}
        for mode, expected_hex in (
            ("light", light_toml["colors"]["primary"]["background"]),
            ("dark", dark_toml["colors"]["primary"]["background"]),
        ):
            with IsolatedEnv(prefix=f"osc11_{mode}_") as iso:
                iso.add_dispatcher(
                    "tmux",
                    rules=[
                        {"exact": ["show", "-gv", f"@theme_bg_{mode}"], "stdout": f"{expected_hex}\n", "rc": 0},
                        {"prefix": ["list-panes"], "stdout": "%1 100 /dev/ttys001 0\n", "rc": 0},
                    ],
                    default={"stdout": "", "rc": 0},
                )
                iso.add_dispatcher(
                    "ps",
                    default={"stdout": "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 claude\n", "rc": 0},
                )
                res = iso.run_bash(
                    THEME_OSC11_SH,
                    args=[mode, str(TMUX_DIR / "agents" / "claude.sh")],
                    extra_env={"TMUX_PROC_ROOT": str(iso.root / "no_proc")},
                )
                self.assertEqual(res.returncode, 0, msg=res.stderr)
                send_calls = [c["argv"] for c in iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "if-shell"]
                self.assertEqual(len(send_calls), 1, msg=send_calls)
                # Extract hex pairs from `send-keys -t '%1' -H 1b 5d ...`
                cmd_str = send_calls[0][-1]
                m_hex = re.search(r"send-keys -t '%1' -H (.+)$", cmd_str)
                self.assertIsNotNone(m_hex, msg=cmd_str)
                assert m_hex is not None
                raw_bytes = bytes(int(tok, 16) for tok in m_hex.group(1).split())
                emitted[mode] = raw_bytes.decode("ascii")

        # Feed those EXACT OSC 11 sequences into nvim's core/theme.lua TermResponse handler
        with IsolatedEnv(prefix="cross_osc11_nvim_") as nvim_iso:
            runner = NvimRunner(nvim_iso)
            res = runner.run_lua(
                f"""
                require("core.theme")
                local function feed(seq)
                  vim.api.nvim_exec_autocmds("TermResponse", {{ data = {{ sequence = seq }} }})
                  return vim.o.background
                end
                local bg_light = feed({emitted["light"]!r})
                local bg_dark = feed({emitted["dark"]!r})
                local bg_light2 = feed({emitted["light"]!r})
                local w = _G.core_theme_watcher
                if w and not w:is_closing() then w:close() end
                return {{ bg_light = bg_light, bg_dark = bg_dark, bg_light2 = bg_light2 }}
                """,
                mode="script",
            )
            self.assertTrue(res.ok, msg=f"error={res.error}\nstderr={res.stderr}")
            self.assertEqual(res.data, {"bg_light": "light", "bg_dark": "dark", "bg_light2": "light"})

    @requires_zsh
    def test_alacritty_theme_list_and_zsh_completion_parity_including_unreadable_toml(self) -> None:
        """`theme list` and zsh `_theme` return identical stems even with chmod 000, dirs, and broken links."""
        themes_dir = self.h.stage_themes()
        (themes_dir / "notes.txt").write_text("ignore\n", encoding="utf-8")
        (themes_dir / "bogus.toml").mkdir()
        (themes_dir / "broken.toml").symlink_to(themes_dir / "does-not-exist.toml")
        secret = themes_dir / "secret.toml"
        secret.write_text("[colors.primary]\nbackground = '#000000'\n", encoding="utf-8")
        secret.chmod(0o000)
        self.addCleanup(lambda: secret.chmod(0o644) if secret.exists() else None)

        r_theme = self.h.run_theme(["list"])
        self.assertEqual(r_theme.returncode, 0, msg=r_theme.stderr)
        theme_names = sorted(line for line in r_theme.stdout.splitlines() if line)

        zsh_bin = shutil.which("zsh")
        assert zsh_bin is not None
        r_zsh = subprocess.run(
            [
                zsh_bin,
                "-fc",
                f'compadd() {{ shift; print -l -- "$@"; }}; source "{ZSH_THEME_COMPLETION}"; CURRENT=2; _theme',
            ],
            env=self.iso.base_env(),
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual(r_zsh.returncode, 0, msg=r_zsh.stderr)
        zsh_all = [line for line in r_zsh.stdout.splitlines() if line]
        self.assertEqual(zsh_all[:2], ["toggle", "list"])
        zsh_names = sorted(zsh_all[2:])

        self.assertEqual(theme_names, zsh_names)
        if os.geteuid() != 0:
            self.assertNotIn("secret", theme_names)
            self.assertNotIn("secret", zsh_names)


class TestTmuxNvimNavigationSeam(unittest.TestCase):
    """Verify real nvim-tmux-navigation.lua commands work against real tmux navigation.conf."""

    @requires_nvim((0, 11))
    @requires_tmux((3, 5))
    def test_nvim_emitted_tmux_commands_drive_real_navigation_conf_with_pid_guard(self) -> None:
        with IsolatedEnv(prefix="cross_nav_nvim_") as nvim_iso:
            runner = NvimRunner(nvim_iso)
            res = runner.run_lua(
                """
                local calls = {}
                _T.stub(vim.api, "nvim_list_uis", function() return { { width = 80, height = 24 } } end)
                _T.stub(vim.fn, "executable", function(cmd) return cmd == "tmux" and 1 or 0 end)
                _T.stub(vim, "system", function(cmd, opts)
                  table.insert(calls, { cmd = cmd, opts = opts })
                  return { wait = function() return { code = 0 } end }
                end)

                local spec = require("plugins.nvim-tmux-navigation")
                spec.init()
                vim.api.nvim_exec_autocmds("VimEnter", {})
                vim.api.nvim_exec_autocmds("VimLeavePre", {})

                return { pid = tostring(vim.fn.getpid()), calls = calls }
                """,
                extra_env={"TMUX": "/tmp/fake,1,0", "TMUX_PANE": "%0"},
            )
            self.assertTrue(res.ok, msg=f"error={res.error}\nstderr={res.stderr}")
            calls = res.data["calls"]
            pid = res.data["pid"]
            # calls[0] = set @is_vim <pid>, calls[1] = watcher sh -c, calls[2] = PID-guarded unset
            set_cmd = calls[0]["cmd"]
            unset_cmd = calls[2]["cmd"]
            self.assertEqual(set_cmd[0], "tmux")
            self.assertEqual(unset_cmd[0], "tmux")

        # Execute those EXACT emitted tmux commands inside a real tmux session with real navigation.conf!
        with IsolatedEnv(prefix="cross_nav_tmux_") as iso:
            conf = make_core_only_conf(iso.root)

            # Extract the actual C-h and C-l bound commands from live navigation.conf
            list_res = tmux_batch(conf, [["list-keys", "-T", "root"]], env=iso.base_env())
            self.assertEqual(list_res.returncode, 0, msg=list_res.stderr)
            nav_cmds: dict[str, list[str]] = {}
            for line in list_res.stdout.splitlines():
                for key in ("C-h", "C-l"):
                    if f" -T root {key} " in line:
                        body = line.split(f" -T root {key} ", 1)[1].strip()
                        nav_cmds[key] = shlex.split(body)
            self.assertEqual(set(nav_cmds), {"C-h", "C-l"}, msg=list_res.stdout)

            # In tmux_batch, the first pane's ID is %0 (matching TMUX_PANE=%0 above)
            # Rewrite set_cmd/unset_cmd target %0 only if needed (it is %0 in a fresh server)
            out_res = tmux_batch(
                conf,
                [
                    ["split-window", "-h"],  # creates pane %1 (index 2), active
                    nav_cmds["C-h"],  # move to pane %0 (index 1)
                    ["display-message", "-p", "#{pane_id}:#{pane_index}"],
                    # 1. Run exact VimEnter command emitted by nvim-tmux-navigation.lua
                    set_cmd[1:],
                    ["display-message", "-p", "-t", "%0", "#{@is_vim}"],
                    # 2. Live C-l binding must stay in pane 1 while @is_vim is set
                    nav_cmds["C-l"],
                    ["display-message", "-p", "#{pane_index}"],
                    # 3. Simulate a newer nvim PID taking ownership of %0; old PID's unset must NOT clear it
                    ["set-option", "-p", "-t", "%0", "@is_vim", "999999"],
                    unset_cmd[1:],
                    ["display-message", "-p", "-t", "%0", "#{@is_vim}"],
                    # 4. Restore original PID; exact VimLeavePre unset MUST clear @is_vim
                    set_cmd[1:],
                    unset_cmd[1:],
                    ["display-message", "-p", "-t", "%0", "#{@is_vim}"],
                    # 5. Live C-l binding now moves to pane 2
                    nav_cmds["C-l"],
                    ["display-message", "-p", "#{pane_index}"],
                ],
                env=iso.base_env(),
            )
            self.assertEqual(out_res.returncode, 0, msg=out_res.stderr)
            lines = out_res.stdout.splitlines()
            self.assertEqual(lines, ["%0:1", pid, "1", "999999", "", "2"])


class TestLayerContractParitySeam(unittest.TestCase):
    """Verify identical *_DISABLE_LAYERS delimiter & dot-dir/dir-entrypoint behavior across nvim, tmux, zsh."""

    @requires_nvim((0, 11))
    @requires_zsh
    def test_disable_delimiters_dot_dirs_and_dir_entrypoints_parity(self) -> None:
        # 1. Delimiter matrix: spaces, commas, and tabs all disable alpha & beta across nvim, tmux, zsh
        for delim_name, disable_val in (("space", "alpha beta"), ("comma", "alpha,beta"), ("tab", "alpha\tbeta")):
            with self.subTest(delim=delim_name):
                # tmux layers.sh
                with IsolatedEnv(prefix="cross_layer_tmux_") as iso:
                    ldir = iso.root / "tmux_cfg"
                    for name in ("alpha", "beta", "gamma", ".hidden"):
                        (ldir / name).mkdir(parents=True)
                        (ldir / name / "init.conf").write_text("# layer\n", encoding="utf-8")
                    (ldir / "dir_entry" / "init.conf").mkdir(parents=True)
                    iso.add_dispatcher("tmux", default={"stdout": "", "rc": 0})
                    r_t = iso.run_bash(
                        LAYERS_SH,
                        args=[str(ldir)],
                        extra_env={"TMUX_DISABLE_LAYERS": disable_val},
                    )
                    self.assertEqual(r_t.returncode, 0, msg=r_t.stderr)
                    sourced = [Path(c["argv"][1]).parent.name for c in iso.read_calls("tmux") if c["argv"][0] == "source-file"]
                    self.assertEqual(sourced, ["gamma"])

                # zsh .zshrc
                with ZshHarness(prefix="cross_layer_zsh_") as zh:
                    cfg = zh.stage_core(
                        layers={
                            "alpha": "LOADED+=(alpha)\n",
                            "beta": "LOADED+=(beta)\n",
                            "gamma": "LOADED+=(gamma)\n",
                        }
                    )
                    (cfg / ".hidden").mkdir()
                    (cfg / ".hidden" / "layer.zsh").write_text("LOADED+=(hidden)\n", encoding="utf-8")
                    (cfg / "dir_entry" / "layer.zsh").mkdir(parents=True)
                    r_z = zh.run(
                        'LOADED=(); source "$HOME/.zshrc"; printf "%s\\n" "${(j:,:)LOADED}"',
                        extra_env={"ZSH_DISABLE_LAYERS": disable_val},
                    )
                    self.assertEqual(r_z.returncode, 0, msg=r_z.stderr)
                    self.assertEqual(r_z.stderr, "")
                    self.assertEqual(r_z.stdout.strip(), "gamma")

                # nvim core/layers.lua
                with IsolatedEnv(prefix="cross_layer_nvim_") as nvim_iso:
                    nr = NvimRunner(nvim_iso, config_mode="copy")
                    lua_dir = nr.config_dir / "lua"
                    for name in ("alpha", "beta", "gamma", ".hidden"):
                        (lua_dir / name).mkdir(parents=True, exist_ok=True)
                        (lua_dir / name / "layer.lua").write_text("return {}\n", encoding="utf-8")
                    (lua_dir / "dir_entry" / "layer.lua").mkdir(parents=True, exist_ok=True)
                    res = nr.run_lua(
                        """
                        local notes = _T.capture_notify()
                        local layers = require("core.layers")
                        layers.load()
                        return { names = layers.names(), notes = notes }
                        """,
                        extra_env={"NVIM_DISABLE_LAYERS": f"{disable_val} dsoman24"},
                    )
                    self.assertTrue(res.ok, msg=res.error)
                    self.assertEqual(res.data["names"], ["gamma"])
                    self.assertEqual(res.data["notes"], [])


class TestZshTmuxAttachSeam(unittest.TestCase):
    """Verify zsh/tmux.zsh attach, recursion guard, and non-zero tmux exit resilience."""

    @requires_zsh
    @requires_pty
    def test_attach_recursion_guard_and_nonzero_tmux_exit_survival(self) -> None:
        with ZshHarness(prefix="cross_zsh_tmux_") as zh:
            zh.iso.add_dispatcher(
                "tmux",
                rules=[{"prefix": ["new-session"], "stdout": "", "stderr": "server failed\n", "rc": 1}],
                default={"stdout": "", "rc": 0},
            )
            # 1. Outside tmux with ZSH_TMUX_ATTACH=1 -> invokes tmux, survives rc=1 cleanly
            rc, out = zh.run_pty_script(
                f'source "{ZSH_TMUX_ATTACH}"; echo "SURVIVED:$?"',
                extra_env={"ZSH_TMUX_ATTACH": "1"},
            )
            self.assertEqual(rc, 0, msg=out)
            self.assertIn(b"SURVIVED:1", out)
            calls = zh.iso.read_calls("tmux")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["argv"], ["new-session", "-A", "-s", "session"])

            # 2. Inside tmux ($TMUX set) -> never recurses into tmux again
            zh.iso.clear_calls()
            rc2, out2 = zh.run_pty_script(
                f'source "{ZSH_TMUX_ATTACH}"; echo "INNER:$?"',
                extra_env={"ZSH_TMUX_ATTACH": "1", "TMUX": "/tmp/tmux-1000/default,123,0"},
            )
            self.assertEqual(rc2, 0, msg=out2)
            self.assertIn(b"INNER:0", out2)
            self.assertEqual(zh.iso.read_calls("tmux"), [])


if __name__ == "__main__":
    unittest.main()
