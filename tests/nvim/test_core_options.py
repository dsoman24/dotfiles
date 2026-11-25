"""Unit tests for nvim/.config/nvim/lua/core/options.lua."""

from __future__ import annotations

import unittest

from tests.common import IsolatedEnv
from tests.nvim.helpers import NvimRunner, requires_nvim


@requires_nvim((0, 11))
class TestCoreOptions(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_opts_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def test_options_snapshot_and_diagnostic_config(self) -> None:
        res = self.runner.run_lua(
            """
            local opts = require("core.options")
            local diag = vim.diagnostic.config()
            return {
              leader = vim.g.mapleader,
              localleader = vim.g.maplocalleader,
              bigfile_size = opts.bigfile_size,
              autosave_delay = opts.autosave_delay,
              number = vim.o.number,
              relativenumber = vim.o.relativenumber,
              signcolumn = vim.o.signcolumn,
              colorcolumn = vim.o.colorcolumn,
              wrap = vim.o.wrap,
              termguicolors = vim.o.termguicolors,
              winborder = vim.o.winborder,
              laststatus = vim.o.laststatus,
              tabstop = vim.o.tabstop,
              shiftwidth = vim.o.shiftwidth,
              expandtab = vim.o.expandtab,
              ignorecase = vim.o.ignorecase,
              smartcase = vim.o.smartcase,
              clipboard = vim.o.clipboard,
              confirm = vim.o.confirm,
              undofile = vim.o.undofile,
              autoread = vim.o.autoread,
              diag_severity_sort = diag.severity_sort,
              diag_update_in_insert = diag.update_in_insert,
              diag_virtual_lines = diag.virtual_lines,
              diag_underline_min = diag.underline and diag.underline.severity and diag.underline.severity.min,
              warn_sev = vim.diagnostic.severity.WARN,
            }
            """
        )
        d = res.data
        self.assertEqual(d["leader"], " ")
        self.assertEqual(d["localleader"], " ")
        self.assertEqual(d["bigfile_size"], 500 * 1024)
        self.assertEqual(d["autosave_delay"], 1000)
        self.assertTrue(d["number"])
        self.assertTrue(d["relativenumber"])
        self.assertEqual(d["signcolumn"], "yes")
        self.assertEqual(d["colorcolumn"], "80")
        self.assertFalse(d["wrap"])
        self.assertTrue(d["termguicolors"])
        self.assertEqual(d["winborder"], "rounded")
        self.assertEqual(d["laststatus"], 3)
        self.assertEqual(d["tabstop"], 2)
        self.assertEqual(d["shiftwidth"], 2)
        self.assertTrue(d["expandtab"])
        self.assertTrue(d["ignorecase"])
        self.assertTrue(d["smartcase"])
        self.assertEqual(d["clipboard"], "")
        self.assertTrue(d["confirm"])
        self.assertTrue(d["undofile"])
        self.assertTrue(d["autoread"])
        self.assertTrue(d["diag_severity_sort"])
        self.assertFalse(d["diag_update_in_insert"])
        self.assertFalse(d["diag_virtual_lines"])
        self.assertEqual(d["diag_underline_min"], d["warn_sev"])

    def test_bigfile_threshold_window_opts_buftype_guard_and_reload_sync(self) -> None:
        exact_500k = self.iso.root / "exact.txt"
        exact_500k.write_bytes(b"a" * (500 * 1024))
        over_500k = self.iso.root / "big.txt"
        over_500k.write_bytes(b"b" * (500 * 1024 + 1))
        small = self.iso.root / "small.txt"
        small.write_text("hello\n", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            local msgs = _T.capture_notify()
            local mp_calls = {{}}
            vim.api.nvim_create_user_command("NoMatchParen", function() table.insert(mp_calls, "off") end, {{}})
            vim.api.nvim_create_user_command("DoMatchParen", function() table.insert(mp_calls, "on") end, {{}})

            local opts = require("core.options")
            vim.cmd.edit({str(exact_500k)!r})
            local exact_is_big = opts.is_big(0)

            vim.cmd.edit({str(over_500k)!r})
            local big_buf = vim.api.nvim_get_current_buf()
            local big_state = {{
              is_big = opts.is_big(big_buf),
              minidiff = vim.b[big_buf].minidiff_disable,
              swapfile = vim.bo[big_buf].swapfile,
              undofile = vim.bo[big_buf].undofile,
              bufhidden = vim.bo[big_buf].bufhidden,
              foldmethod = vim.wo.foldmethod,
              cursorline = vim.wo.cursorline,
              relativenumber = vim.wo.relativenumber,
              laststatus = vim.o.laststatus,
            }}

            -- Reloading core.options WHILE inside bigfile must keep laststatus=0 and big_active synced!
            local old_timer = _G.core_idle_timer
            package.loaded["core.options"] = nil
            require("core.options")
            local old_timer_closed = old_timer:is_closing()
            local ls_after_reload_in_big = vim.o.laststatus

            -- Entering buftype="nofile" (e.g. NvimTree/float) must keep laststatus=0
            local tree = vim.api.nvim_create_buf(false, true)
            vim.bo[tree].buftype = "nofile"
            vim.api.nvim_set_current_buf(tree)
            local ls_on_nofile = vim.o.laststatus

            -- Entering small normal file must restore laststatus=3 and call DoMatchParen!
            vim.cmd.edit({str(small)!r})
            local ls_on_small = vim.o.laststatus

            return {{
              exact_is_big = exact_is_big,
              big_state = big_state,
              old_timer_closed = old_timer_closed,
              ls_after_reload_in_big = ls_after_reload_in_big,
              ls_on_nofile = ls_on_nofile,
              ls_on_small = ls_on_small,
              mp_calls = mp_calls,
              msgs = msgs,
            }}
            """
        )
        d = res.data
        self.assertFalse(d["exact_is_big"])
        self.assertTrue(d["big_state"]["is_big"])
        self.assertTrue(d["big_state"]["minidiff"])
        self.assertFalse(d["big_state"]["swapfile"])
        self.assertFalse(d["big_state"]["undofile"])
        self.assertEqual(d["big_state"]["bufhidden"], "unload")
        self.assertEqual(d["big_state"]["foldmethod"], "manual")
        self.assertFalse(d["big_state"]["cursorline"])
        self.assertFalse(d["big_state"]["relativenumber"])
        self.assertEqual(d["big_state"]["laststatus"], 0)
        self.assertTrue(d["old_timer_closed"])
        self.assertEqual(d["ls_after_reload_in_big"], 0)
        self.assertEqual(d["ls_on_nofile"], 0)
        self.assertEqual(d["ls_on_small"], 3)
        self.assertEqual(d["mp_calls"][-1], "on")
        self.assertTrue(any("Big file mode" in m["msg"] for m in d["msgs"]))

    def test_autosave_debounce_guards_and_write_error_recovery(self) -> None:
        f1 = self.iso.root / "autosave.txt"
        f1.write_text("v1\n", encoding="utf-8")
        ro_file = self.iso.root / "ro.txt"
        ro_file.write_text("orig\n", encoding="utf-8")
        missing_parent = self.iso.root / "gone_dir" / "fail.txt"

        res = self.runner.run_lua(
            f"""
            local msgs = _T.capture_notify()
            local opts = require("core.options")
            opts.autosave_delay = 20

            local saw_autosaving = false
            vim.api.nvim_create_autocmd("BufWritePre", {{
              callback = function(a)
                if vim.b[a.buf].autosaving then saw_autosaving = true end
              end,
            }})

            vim.cmd.edit({str(f1)!r})
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "v2" }})
            vim.api.nvim_exec_autocmds("TextChanged", {{ buffer = 0 }})
            local saved = _T.wait(function() return not vim.bo.modified end, 1500)
            local autosaving_after = vim.b.autosaving

            -- Readonly buffer must NOT autosave on BufLeave
            vim.cmd.edit({str(ro_file)!r})
            vim.bo.readonly = true
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "ro_edit" }})
            vim.api.nvim_exec_autocmds("BufLeave", {{ buffer = 0 }})
            local ro_still_mod = vim.bo.modified

            -- Write failure notifies stripped error and restores confirm=true
            vim.cmd.edit({str(missing_parent)!r})
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "cant_write" }})
            vim.api.nvim_exec_autocmds("BufLeave", {{ buffer = 0 }})
            local confirm_after = vim.o.confirm
            local fail_autosaving = vim.b.autosaving

            return {{
              saved = saved,
              saw_autosaving = saw_autosaving,
              autosaving_after = autosaving_after,
              ro_still_mod = ro_still_mod,
              confirm_after = confirm_after,
              fail_autosaving = fail_autosaving,
              msgs = msgs,
            }}
            """
        )
        d = res.data
        self.assertTrue(d["saved"])
        self.assertTrue(d["saw_autosaving"])
        self.assertIsNone(d.get("autosaving_after"))
        self.assertEqual(f1.read_text(encoding="utf-8"), "v2\n")
        self.assertTrue(d["ro_still_mod"])
        self.assertEqual(ro_file.read_text(encoding="utf-8"), "orig\n")
        self.assertTrue(d["confirm_after"])
        self.assertIsNone(d.get("fail_autosaving"))
        self.assertTrue(any(m["level"] == 4 for m in d["msgs"]))

    def test_cursorhold_diagnostic_float_ignores_ambient_and_blocks_on_cursor_float(self) -> None:
        res = self.runner.run_lua(
            """
            require("core.options")
            local ns = vim.api.nvim_create_namespace("test_diag")
            local buf = vim.api.nvim_get_current_buf()
            vim.api.nvim_buf_set_lines(buf, 0, -1, false, { "local x = 1" })
            vim.diagnostic.set(ns, buf, {
              { lnum = 0, col = 0, message = "sample err", severity = vim.diagnostic.severity.ERROR },
            })

            -- Open ambient floats: editor-relative (snacks.notifier) and non-focusable win-relative (neominimap)
            local amb_buf = vim.api.nvim_create_buf(false, true)
            local amb_win = vim.api.nvim_open_win(amb_buf, false, {
              relative = "editor", row = 0, col = 0, width = 10, height = 2, focusable = false,
            })
            local mm_buf = vim.api.nvim_create_buf(false, true)
            local mm_win = vim.api.nvim_open_win(mm_buf, false, {
              relative = "win", win = 0, row = 0, col = 0, width = 5, height = 5, focusable = false,
            })

            local function count_non_ambient_floats()
              local c = 0
              for _, w in ipairs(vim.api.nvim_tabpage_list_wins(0)) do
                if w ~= amb_win and w ~= mm_win and vim.api.nvim_win_get_config(w).relative ~= "" then
                  c = c + 1
                end
              end
              return c
            end

            -- Ambient floats must NOT block diagnostic hover
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            local after_first = count_non_ambient_floats()

            -- Re-firing CursorHold while diagnostic float open must NOT stack a second float
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            local after_second = count_non_ambient_floats()

            -- Close diagnostic float, open an external cursor float (simulates LSP K) -> must block
            for _, w in ipairs(vim.api.nvim_tabpage_list_wins(0)) do
              if w ~= amb_win and w ~= mm_win and vim.api.nvim_win_get_config(w).relative ~= "" then
                vim.api.nvim_win_close(w, true)
              end
            end
            local ext_buf = vim.api.nvim_create_buf(false, true)
            vim.api.nvim_open_win(ext_buf, false, {
              relative = "cursor", row = 1, col = 0, width = 10, height = 2,
            })
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            local after_ext_cursor = count_non_ambient_floats()

            vim.api.nvim_win_close(amb_win, true)
            vim.api.nvim_win_close(mm_win, true)
            return {
              after_first = after_first,
              after_second = after_second,
              after_ext_cursor = after_ext_cursor,
            }
            """
        )
        self.assertEqual(res.data["after_first"], 1)
        self.assertEqual(res.data["after_second"], 1)
        self.assertEqual(res.data["after_ext_cursor"], 1)


if __name__ == "__main__":
    unittest.main()
