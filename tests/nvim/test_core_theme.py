"""Unit tests for nvim/.config/nvim/lua/core/theme.lua (headless + live fs_event via nvim -l)."""

from __future__ import annotations

import unittest

from tests.common import IsolatedEnv
from tests.nvim.helpers import NvimRunner, requires_nvim


@requires_nvim((0, 11))
class TestCoreTheme(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_theme_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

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

    def test_tmux_precedence_and_missing_tmux_does_not_crash(self) -> None:
        # 1. With tmux shim reporting light, absent state file -> async M.sync() sets light
        self.iso.add_dispatcher("tmux", default={"stdout": "light\n", "rc": 0})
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

        # 2. Regression test for HIGH bug: TMUX set but tmux binary missing from PATH must NOT crash!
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
            local bg_light4 = osc("\\027]11;rgb:fdfd/f6f6/e3e3\\027\\\\")
            local bg_dark4 = osc("\\027]11;rgb:0000/2b2b/3636\\027\\\\")
            local bg_thresh_hi = osc("\\027]11;rgb:8000/8000/8000\\007")
            local bg_thresh_lo = osc("\\027]11;rgb:7fff/7fff/7fff\\007")
            local bg_green = osc("\\027]11;rgba:00/ff/00/ff\\007")
            local bg_blue = osc("\\027]11;rgb:00/00/ff\\007")
            local bg_ignored = osc("\\027]10;rgb:ffff/ffff/ffff\\007") -- OSC 10 ignored

            -- Reload closes old watcher cleanly (even if already closing)
            w1:close()
            package.loaded["core.theme"] = nil
            require("core.theme")
            local w2 = _G.core_theme_watcher
            local w2_open = (w2 ~= nil and not w2:is_closing())
            if w2 and not w2:is_closing() then w2:close() end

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
              w2_open = w2_open,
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
        self.assertTrue(d["w2_open"])


if __name__ == "__main__":
    unittest.main()
