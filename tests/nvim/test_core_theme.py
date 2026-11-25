"""Unit tests for nvim/.config/nvim/lua/core/theme.lua (headless + live fs_event via nvim -l)."""

from __future__ import annotations

import textwrap
import unittest

from tests.common import IsolatedEnv, PYTHON
from tests.nvim.helpers import NvimRunner, requires_nvim


@requires_nvim((0, 11))
class TestCoreTheme(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_theme_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def _install_file_backed_tmux(self, control_file, log_file) -> None:
        """Install a tmux script shim whose rc|stdout comes from control_file."""
        script = textwrap.dedent(
            f"""#!{PYTHON}
import json, sys
from pathlib import Path

with open({str(log_file)!r}, "a", encoding="utf-8") as lf:
    lf.write(json.dumps(sys.argv[1:]) + "\\n")

raw = Path({str(control_file)!r}).read_text(encoding="utf-8")
rc_str, _, out = raw.partition("|")
if out:
    sys.stdout.write(out)
    sys.stdout.flush()
sys.exit(int(rc_str))
"""
        )
        self.iso.add_script_shim("tmux", script)

    def test_headless_guard_apply_and_state_file_matrix(self) -> None:
        res = self.runner.run_lua(
            f"""
            local theme = require("core.theme")

            -- In --headless: no watcher, no core.theme autocmds created
            local has_watcher = (_G.core_theme_watcher ~= nil)
            local aucmds = vim.api.nvim_get_autocmds({{ group = "core.theme" }})

            -- M.apply only writes vim.o.background when it actually differs
            local bg_sets = 0
            local orig_set = vim.api.nvim_set_option_value
            vim.api.nvim_set_option_value = function(name, val, opts)
              if name == "background" then bg_sets = bg_sets + 1 end
              return orig_set(name, val, opts)
            end
            vim.o.background = "dark"
            bg_sets = 0
            theme.apply("dark")
            local after_same = bg_sets
            theme.apply("light")
            local after_diff = bg_sets
            vim.api.nvim_set_option_value = orig_set

            -- State file matrix via M.sync() / :ThemeSync
            local sf = {str(self.iso.state / "theme")!r}
            local function check(content, start_bg)
              vim.o.background = start_bg
              local f = assert(io.open(sf, "w"))
              f:write(content)
              f:close()
              vim.cmd("ThemeSync")
              return vim.o.background
            end

            local m_light = check("  solarized-light \\n", "dark")
            local m_dark = check("solarized-dark\\n", "light")
            local m_case = check("Solarized-Light\\n", "light") -- case-sensitive -> dark
            local m_multi = check("solarized-light\\nsolarized-dark\\n", "dark")
            local m_empty = check("   \\n", "light") -- empty falls through -> unchanged in headless

            return {{
              has_watcher = has_watcher,
              aucmd_count = #aucmds,
              after_same = after_same,
              after_diff = after_diff,
              m_light = m_light,
              m_dark = m_dark,
              m_case = m_case,
              m_multi = m_multi,
              m_empty = m_empty,
            }}
            """
        )
        d = res.data
        self.assertFalse(d["has_watcher"])
        self.assertEqual(d["aucmd_count"], 0)
        self.assertEqual(d["after_same"], 0)
        self.assertEqual(d["after_diff"], 1)
        self.assertEqual(d["m_light"], "light")
        self.assertEqual(d["m_dark"], "dark")
        self.assertEqual(d["m_case"], "dark")
        self.assertEqual(d["m_multi"], "light")
        self.assertEqual(d["m_empty"], "light")

    def test_tmux_sync_startup_async_and_missing_tmux_does_not_crash(self) -> None:
        # 1. Synchronous tmux_theme_sync() on startup in script mode (no state/theme)
        self.iso.add_dispatcher("tmux", default={"stdout": "light\n", "rc": 0})
        res_sync_start = self.runner.run_lua(
            """
            local before_bg = vim.o.background
            local theme = require("core.theme")
            local immediate_bg = vim.o.background
            local was_set = vim.api.nvim_get_option_info2("background", {}).was_set
            if _G.core_theme_watcher and not _G.core_theme_watcher:is_closing() then
              _G.core_theme_watcher:close()
            end
            return { before_bg = before_bg, immediate_bg = immediate_bg, was_set = was_set }
            """,
            mode="script",
            extra_env={"TMUX": "/tmp/fake,1,0"},
        )
        self.assertEqual(res_sync_start.data["before_bg"], "dark")
        self.assertEqual(res_sync_start.data["immediate_bg"], "light")
        self.assertTrue(res_sync_start.data["was_set"])
        tmux_calls = self.iso.read_calls("tmux")
        self.assertEqual(len(tmux_calls), 1)
        self.assertEqual(tmux_calls[0]["argv"], ["display-message", "-p", "#{client_theme}"])

        # 2. Headless async M.sync() with tmux shim reporting light
        res_tmux = self.runner.run_lua(
            """
            vim.o.background = "dark"
            local theme = require("core.theme")
            theme.sync()
            local ok = _T.wait(function() return vim.o.background == "light" end, 1500)
            return { ok = ok, bg = vim.o.background }
            """,
            extra_env={"TMUX": "/tmp/fake,1,0"},
        )
        self.assertTrue(res_tmux.data["ok"])
        self.assertEqual(res_tmux.data["bg"], "light")

        # 3. Regression test for HIGH bug: TMUX set but tmux binary missing from PATH must NOT crash!
        no_tmux_path = self.iso.make_restricted_path(exclude={"tmux"}, prepend_shims=False)
        res_missing = self.runner.run_lua(
            """
            vim.o.background = "dark"
            local theme = require("core.theme")
            theme.sync()
            vim.wait(50)
            return { bg = vim.o.background }
            """,
            extra_env={"TMUX": "/tmp/fake,1,0", "XDG_STATE_HOME": ""},
            path=no_tmux_path,
        )
        self.assertEqual(res_missing.data["bg"], "dark")

    def test_precedence_matrix_state_tmux_and_osc11(self) -> None:
        # Case A: state file beats tmux (0 tmux calls on both startup and M.sync) AND beats OSC 11
        self.iso.clear_calls()
        self.iso.add_dispatcher("tmux", default={"stdout": "light\n", "rc": 0})
        state_file = self.iso.state / "theme"
        state_file.write_text("solarized-dark\n", encoding="utf-8")

        res_state_wins = self.runner.run_lua(
            """
            vim.o.background = "light"
            local theme = require("core.theme")
            local after_init = vim.o.background

            -- M.sync() must also stop at state file without invoking tmux
            theme.sync()
            vim.wait(40)
            local after_sync = vim.o.background

            -- OSC 11 TermResponse for light must be ignored while state file exists
            vim.api.nvim_exec_autocmds("TermResponse", {
              data = { sequence = "\\027]11;rgb:fdfd/f6f6/e3e3\\027\\\\" },
            })
            vim.wait(40)
            local after_osc = vim.o.background

            if _G.core_theme_watcher and not _G.core_theme_watcher:is_closing() then
              _G.core_theme_watcher:close()
            end
            return { after_init = after_init, after_sync = after_sync, after_osc = after_osc }
            """,
            mode="script",
            extra_env={"TMUX": "/tmp/fake,1,0"},
        )
        self.assertEqual(res_state_wins.data["after_init"], "dark")
        self.assertEqual(res_state_wins.data["after_sync"], "dark")
        self.assertEqual(res_state_wins.data["after_osc"], "dark")
        self.assertEqual(self.iso.read_calls("tmux"), [])

        # Case B: tmux beats OSC 11 TermResponse (no state file)
        state_file.unlink()
        self.iso.clear_calls()
        self.iso.add_dispatcher("tmux", default={"stdout": "dark\n", "rc": 0})

        res_tmux_wins = self.runner.run_lua(
            f"""
            local function tmux_call_count()
              local f = io.open({str(self.iso.call_log)!r}, "r")
              if not f then return 0 end
              local n = 0
              for _ in f:lines() do n = n + 1 end
              f:close()
              return n
            end

            require("core.theme")
            local calls_after_init = tmux_call_count()

            -- Fire LIGHT OSC 11 while tmux reports dark -> tmux must win
            vim.api.nvim_exec_autocmds("TermResponse", {{
              data = {{ sequence = "\\027]11;rgb:fdfd/f6f6/e3e3\\027\\\\" }},
            }})
            local ran_async = _T.wait(function() return tmux_call_count() >= calls_after_init + 1 end, 1500)
            vim.wait(50) -- let vim.schedule callback run
            local bg_with_tmux = vim.o.background

            -- Positive control: once TMUX is unset, the same light OSC 11 applies
            vim.env.TMUX = nil
            vim.api.nvim_exec_autocmds("TermResponse", {{
              data = {{ sequence = "\\027]11;rgb:fdfd/f6f6/e3e3\\027\\\\" }},
            }})
            local bg_without_tmux = vim.o.background

            if _G.core_theme_watcher and not _G.core_theme_watcher:is_closing() then
              _G.core_theme_watcher:close()
            end
            return {{
              calls_after_init = calls_after_init,
              ran_async = ran_async,
              bg_with_tmux = bg_with_tmux,
              bg_without_tmux = bg_without_tmux,
            }}
            """,
            mode="script",
            extra_env={"TMUX": "/tmp/fake,1,0"},
        )
        d = res_tmux_wins.data
        self.assertEqual(d["calls_after_init"], 1)
        self.assertTrue(d["ran_async"])
        self.assertEqual(d["bg_with_tmux"], "dark")
        self.assertEqual(d["bg_without_tmux"], "light")

    def test_tmux_ping_fs_event_ignores_unrelated_and_parse_tmux_errors(self) -> None:
        ctrl = self.iso.tmp / "tmux_ctrl.txt"
        log = self.iso.tmp / "tmux_log.jsonl"
        ctrl.write_text("0|dark\n", encoding="utf-8")
        self._install_file_backed_tmux(ctrl, log)

        res = self.runner.run_lua(
            f"""
            local ctrl_path = {str(ctrl)!r}
            local log_path = {str(log)!r}
            local state_dir = {str(self.iso.state)!r}

            local function set_tmux(rc, out)
              local f = assert(io.open(ctrl_path, "w"))
              f:write(tostring(rc) .. "|" .. out)
              f:close()
            end
            local function tmux_calls()
              local f = io.open(log_path, "r")
              if not f then return 0 end
              local n = 0
              for _ in f:lines() do n = n + 1 end
              f:close()
              return n
            end

            local theme = require("core.theme")
            local init_bg = vim.o.background
            vim.wait(40)

            -- Switch tmux response to light, then write an UNRELATED file in state_dir
            set_tmux(0, "light\\n")
            local calls_before_unrelated = tmux_calls()
            local uf = assert(io.open(state_dir .. "/unrelated", "w"))
            uf:write("ignored\\n")
            uf:close()
            vim.wait(120)
            local bg_after_unrelated = vim.o.background
            local calls_after_unrelated = tmux_calls()

            -- Now touch tmux-theme ping file -> fs_event triggers M.sync() -> switches to light
            local pf = assert(io.open(state_dir .. "/tmux-theme", "w"))
            pf:write("1\\n")
            pf:close()
            local switched_on_ping = _T.wait(function() return vim.o.background == "light" end, 2000)

            -- parse_tmux_theme error cases: non-0 rc, empty stdout, invalid stdout
            -- Stub UI + io.stdout so fallthrough to query_osc11() is deterministically observed.
            local writes = {{}}
            local orig_uis = vim.api.nvim_list_uis
            local orig_stdout = io.stdout
            vim.api.nvim_list_uis = function() return {{ {{ chan = 1 }} }} end
            io.stdout = {{
              write = function(_, s) table.insert(writes, s) end,
              flush = function() end,
            }}

            local function run_bad_tmux(rc, out)
              local prev = #writes
              vim.o.background = "dark"
              set_tmux(rc, out)
              theme.sync()
              local fell_through = _T.wait(function() return #writes > prev end, 1500)
              return {{ fell_through = fell_through, bg = vim.o.background }}
            end

            local bad_rc = run_bad_tmux(1, "light\\n")
            local bad_empty = run_bad_tmux(0, "   \\n")
            local bad_invalid = run_bad_tmux(0, "purple\\n")

            -- Also verify tmux_theme_sync() handles non-0 rc on startup reload without changing bg
            set_tmux(1, "light\\n")
            vim.o.background = "dark"
            local prev_writes = #writes
            package.loaded["core.theme"] = nil
            require("core.theme")
            local sync_err_bg = vim.o.background
            local sync_err_queried = (#writes == prev_writes + 1)

            vim.api.nvim_list_uis = orig_uis
            io.stdout = orig_stdout
            if _G.core_theme_watcher and not _G.core_theme_watcher:is_closing() then
              _G.core_theme_watcher:close()
            end

            return {{
              init_bg = init_bg,
              bg_after_unrelated = bg_after_unrelated,
              unrelated_delta = calls_after_unrelated - calls_before_unrelated,
              switched_on_ping = switched_on_ping,
              bad_rc = bad_rc,
              bad_empty = bad_empty,
              bad_invalid = bad_invalid,
              sync_err_bg = sync_err_bg,
              sync_err_queried = sync_err_queried,
              all_osc11_query = (#writes == 4 and writes[1] == "\\027]11;?\\007" and writes[4] == "\\027]11;?\\007"),
            }}
            """,
            mode="script",
            extra_env={"TMUX": "/tmp/fake,1,0"},
        )
        d = res.data
        self.assertEqual(d["init_bg"], "dark")
        self.assertEqual(d["bg_after_unrelated"], "dark")
        self.assertEqual(d["unrelated_delta"], 0)
        self.assertTrue(d["switched_on_ping"])
        for key in ("bad_rc", "bad_empty", "bad_invalid"):
            self.assertTrue(d[key]["fell_through"], key)
            self.assertEqual(d[key]["bg"], "dark", key)
        self.assertEqual(d["sync_err_bg"], "dark")
        self.assertTrue(d["sync_err_queried"])
        self.assertTrue(d["all_osc11_query"])

    def test_uienter_query_osc11_focusgained_nested_and_was_set_mark(self) -> None:
        res = self.runner.run_lua(
            f"""
            local sf = {str(self.iso.state / "theme")!r}
            local was_set_before = vim.api.nvim_get_option_info2("background", {{}}).was_set

            -- No state file, no TMUX, no UI yet -> marks was_set=true and schedules UIEnter (once=true)
            local theme = require("core.theme")
            local was_set_after = vim.api.nvim_get_option_info2("background", {{}}).was_set
            local uienter_before = vim.api.nvim_get_autocmds({{ group = "core.theme", event = "UIEnter" }})

            local writes = {{}}
            local flushes = 0
            local orig_stdout = io.stdout
            io.stdout = {{
              write = function(_, s) table.insert(writes, s) end,
              flush = function() flushes = flushes + 1 end,
            }}

            -- Without UI present, M.sync() -> query_osc11() does not write
            theme.sync()
            local writes_no_ui = #writes

            -- Stub UI present, fire UIEnter twice -> fires once (once=true) with OSC 11 query
            local orig_uis = vim.api.nvim_list_uis
            vim.api.nvim_list_uis = function() return {{ {{ chan = 1 }} }} end
            vim.api.nvim_exec_autocmds("UIEnter", {{}})
            vim.api.nvim_exec_autocmds("UIEnter", {{}})
            local uienter_after = vim.api.nvim_get_autocmds({{ group = "core.theme", event = "UIEnter" }})
            local writes_after_uienter = #writes
            local flushes_after_uienter = flushes

            -- Reload while UI is ALREADY present -> sync_initial() calls query_osc11() directly, no UIEnter
            package.loaded["core.theme"] = nil
            require("core.theme")
            local uienter_with_ui = vim.api.nvim_get_autocmds({{ group = "core.theme", event = "UIEnter" }})
            local writes_direct = #writes

            vim.api.nvim_list_uis = orig_uis
            io.stdout = orig_stdout

            -- FocusGained (nested=true) triggers M.sync() AND fires OptionSet for background
            local optset_events = 0
            vim.api.nvim_create_autocmd("OptionSet", {{
              pattern = "background",
              callback = function() optset_events = optset_events + 1 end,
            }})
            vim.o.background = "dark"
            optset_events = 0
            local f = assert(io.open(sf, "w"))
            f:write("solarized-light\\n")
            f:close()
            vim.api.nvim_exec_autocmds("FocusGained", {{}})
            local bg_after_focus = vim.o.background

            if _G.core_theme_watcher and not _G.core_theme_watcher:is_closing() then
              _G.core_theme_watcher:close()
            end

            return {{
              was_set_before = was_set_before,
              was_set_after = was_set_after,
              uienter_count_before = #uienter_before,
              uienter_once = uienter_before[1] and uienter_before[1].once,
              uienter_count_after = #uienter_after,
              uienter_with_ui_count = #uienter_with_ui,
              writes_no_ui = writes_no_ui,
              writes_after_uienter = writes_after_uienter,
              flushes_after_uienter = flushes_after_uienter,
              writes_direct = writes_direct,
              first_write = writes[1],
              second_write = writes[2],
              bg_after_focus = bg_after_focus,
              optset_events = optset_events,
            }}
            """,
            mode="script",
        )
        d = res.data
        self.assertFalse(d["was_set_before"])
        self.assertTrue(d["was_set_after"])
        self.assertEqual(d["uienter_count_before"], 1)
        self.assertTrue(d["uienter_once"])
        self.assertEqual(d["uienter_count_after"], 0)
        self.assertEqual(d["uienter_with_ui_count"], 0)
        self.assertEqual(d["writes_no_ui"], 0)
        self.assertEqual(d["writes_after_uienter"], 1)
        self.assertEqual(d["flushes_after_uienter"], 1)
        self.assertEqual(d["writes_direct"], 2)
        self.assertEqual(d["first_write"], "\x1b]11;?\x07")
        self.assertEqual(d["second_write"], "\x1b]11;?\x07")
        self.assertEqual(d["bg_after_focus"], "light")
        self.assertEqual(d["optset_events"], 1)

    def test_script_mode_osc11_parsing_live_fs_event_and_reload_cleanup(self) -> None:
        # mode="script" (`nvim -l`) omits "--headless" from vim.v.argv so start_ui_theme() + real fs_event run!
        (self.iso.state / "theme").write_text("solarized-light\n", encoding="utf-8")
        res = self.runner.run_lua(
            f"""
            local theme = require("core.theme")
            local init_bg = vim.o.background
            local w1 = _G.core_theme_watcher
            assert(w1 ~= nil, "expected live fs_event watcher in script mode")

            -- Live fs_event: write "solarized-dark" to state/theme and wait for 25ms debounced M.sync()
            local sf = {str(self.iso.state / "theme")!r}
            local f = assert(io.open(sf, "w"))
            f:write("solarized-dark\\n")
            f:close()
            local switched = _T.wait(function() return vim.o.background == "dark" end, 2000)

            -- Remove state file so TermResponse OSC 11 parsing takes effect
            os.remove(sf)
            local function osc(seq)
              vim.api.nvim_exec_autocmds("TermResponse", {{ data = {{ sequence = seq }} }})
              return vim.o.background
            end
            local function osc_raw(data)
              vim.api.nvim_exec_autocmds("TermResponse", {{ data = data }})
              return vim.o.background
            end

            local bg_light4 = osc("\\027]11;rgb:fdfd/f6f6/e3e3\\027\\\\")
            local bg_dark4 = osc("\\027]11;rgb:0000/2b2b/3636\\027\\\\")
            local bg_thresh_hi = osc("\\027]11;rgb:8000/8000/8000\\007")
            local bg_thresh_lo = osc("\\027]11;rgb:7fff/7fff/7fff\\007")
            local bg_green = osc("\\027]11;rgba:00/ff/00/ff\\007")
            local bg_blue = osc("\\027]11;rgb:00/00/ff\\007")
            local bg_ignored = osc("\\027]10;rgb:ffff/ffff/ffff\\007") -- OSC 10 ignored

            -- 0.10 raw-string args.data + 1-digit + 3-digit + malformed sequences
            local bg_raw_light = osc_raw("\\027]11;rgb:ffff/ffff/ffff\\007")
            local bg_raw_dark = osc_raw("\\027]11;rgb:0000/0000/0000\\007")
            local bg_1dig_light = osc("\\027]11;rgb:f/f/f\\007")
            local bg_1dig_dark = osc("\\027]11;rgb:0/0/0\\007")
            local bg_3dig_light = osc("\\027]11;rgb:fff/fff/fff\\007")
            local bg_3dig_dark = osc("\\027]11;rgb:111/111/111\\007")

            -- Malformed / non-string args.data must leave background unchanged ("dark")
            local bg_mal_nonhex = osc("\\027]11;rgb:zzzz/ffff/ffff\\007")
            local bg_mal_short = osc("\\027]11;rgb:ffff/ffff\\007")
            local bg_mal_garbage = osc("not-osc11")
            local bg_mal_num = osc_raw(12345)
            local bg_mal_empty_tbl = osc_raw({{}})
            vim.api.nvim_exec_autocmds("TermResponse", {{}})
            local bg_mal_nil = vim.o.background

            -- Reload while w1 is STILL OPEN must close w1 and create a new distinct w2!
            local w1_open_before_reload = not w1:is_closing()
            package.loaded["core.theme"] = nil
            require("core.theme")
            local w2 = _G.core_theme_watcher
            local w1_closed_by_reload = w1:is_closing()
            local w2_distinct_and_open = (w2 ~= nil and w2 ~= w1 and not w2:is_closing())

            -- Separately verify reloading when previous watcher is ALREADY closed does not crash
            w2:close()
            package.loaded["core.theme"] = nil
            require("core.theme")
            local w3 = _G.core_theme_watcher
            local w3_open = (w3 ~= nil and w3 ~= w2 and not w3:is_closing())
            if w3 and not w3:is_closing() then w3:close() end

            return {{
              init_bg = init_bg,
              switched = switched,
              bg_light4 = bg_light4,
              bg_dark4 = bg_dark4,
              bg_thresh_hi = bg_thresh_hi,
              bg_thresh_lo = bg_thresh_lo,
              bg_green = bg_green,
              bg_blue = bg_blue,
              bg_ignored = bg_ignored,
              bg_raw_light = bg_raw_light,
              bg_raw_dark = bg_raw_dark,
              bg_1dig_light = bg_1dig_light,
              bg_1dig_dark = bg_1dig_dark,
              bg_3dig_light = bg_3dig_light,
              bg_3dig_dark = bg_3dig_dark,
              bg_mal_nonhex = bg_mal_nonhex,
              bg_mal_short = bg_mal_short,
              bg_mal_garbage = bg_mal_garbage,
              bg_mal_num = bg_mal_num,
              bg_mal_empty_tbl = bg_mal_empty_tbl,
              bg_mal_nil = bg_mal_nil,
              w1_open_before_reload = w1_open_before_reload,
              w1_closed_by_reload = w1_closed_by_reload,
              w2_distinct_and_open = w2_distinct_and_open,
              w3_open = w3_open,
            }}
            """,
            mode="script",
        )
        d = res.data
        self.assertEqual(d["init_bg"], "light")
        self.assertTrue(d["switched"])
        self.assertEqual(d["bg_light4"], "light")
        self.assertEqual(d["bg_dark4"], "dark")
        self.assertEqual(d["bg_thresh_hi"], "light")
        self.assertEqual(d["bg_thresh_lo"], "dark")
        self.assertEqual(d["bg_green"], "light")
        self.assertEqual(d["bg_blue"], "dark")
        self.assertEqual(d["bg_ignored"], "dark")
        self.assertEqual(d["bg_raw_light"], "light")
        self.assertEqual(d["bg_raw_dark"], "dark")
        self.assertEqual(d["bg_1dig_light"], "light")
        self.assertEqual(d["bg_1dig_dark"], "dark")
        self.assertEqual(d["bg_3dig_light"], "light")
        self.assertEqual(d["bg_3dig_dark"], "dark")
        for key in (
            "bg_mal_nonhex",
            "bg_mal_short",
            "bg_mal_garbage",
            "bg_mal_num",
            "bg_mal_empty_tbl",
            "bg_mal_nil",
        ):
            self.assertEqual(d[key], "dark", key)
        self.assertTrue(d["w1_open_before_reload"])
        self.assertTrue(d["w1_closed_by_reload"])
        self.assertTrue(d["w2_distinct_and_open"])
        self.assertTrue(d["w3_open"])


if __name__ == "__main__":
    unittest.main()
