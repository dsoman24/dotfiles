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
            local sev = vim.diagnostic.severity
            return {
              leader = vim.g.mapleader,
              localleader = vim.g.maplocalleader,
              bigfile_size = opts.bigfile_size,
              autosave_delay = opts.autosave_delay,
              number = vim.o.number,
              relativenumber = vim.o.relativenumber,
              signcolumn = vim.o.signcolumn,
              colorcolumn = vim.o.colorcolumn,
              cursorline = vim.o.cursorline,
              wrap = vim.o.wrap,
              scrolloff = vim.o.scrolloff,
              sidescrolloff = vim.o.sidescrolloff,
              termguicolors = vim.o.termguicolors,
              showmode = vim.o.showmode,
              mouse = vim.o.mouse,
              winborder = vim.o.winborder,
              splitright = vim.o.splitright,
              splitbelow = vim.o.splitbelow,
              laststatus = vim.o.laststatus,
              tabstop = vim.o.tabstop,
              shiftwidth = vim.o.shiftwidth,
              softtabstop = vim.o.softtabstop,
              expandtab = vim.o.expandtab,
              smartindent = vim.o.smartindent,
              cindent = vim.o.cindent,
              ignorecase = vim.o.ignorecase,
              smartcase = vim.o.smartcase,
              hlsearch = vim.o.hlsearch,
              clipboard = vim.o.clipboard,
              inccommand = vim.o.inccommand,
              confirm = vim.o.confirm,
              timeoutlen = vim.o.timeoutlen,
              updatetime = vim.o.updatetime,
              undofile = vim.o.undofile,
              autoread = vim.o.autoread,
              diffopt = vim.o.diffopt,
              diag_virtual_text = diag.virtual_text,
              diag_severity_sort = diag.severity_sort,
              diag_update_in_insert = diag.update_in_insert,
              diag_virtual_lines = diag.virtual_lines,
              diag_underline_min = diag.underline and diag.underline.severity and diag.underline.severity.min,
              diag_float = diag.float,
              diag_signs = {
                error = diag.signs and diag.signs.text and diag.signs.text[sev.ERROR],
                warn = diag.signs and diag.signs.text and diag.signs.text[sev.WARN],
                info = diag.signs and diag.signs.text and diag.signs.text[sev.INFO],
                hint = diag.signs and diag.signs.text and diag.signs.text[sev.HINT],
              },
              warn_sev = sev.WARN,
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
        self.assertTrue(d["cursorline"])
        self.assertFalse(d["wrap"])
        self.assertEqual(d["scrolloff"], 8)
        self.assertEqual(d["sidescrolloff"], 8)
        self.assertTrue(d["termguicolors"])
        self.assertFalse(d["showmode"])
        self.assertEqual(d["mouse"], "a")
        self.assertEqual(d["winborder"], "rounded")
        self.assertTrue(d["splitright"])
        self.assertTrue(d["splitbelow"])
        self.assertEqual(d["laststatus"], 3)
        self.assertEqual(d["tabstop"], 2)
        self.assertEqual(d["shiftwidth"], 2)
        self.assertEqual(d["softtabstop"], 2)
        self.assertTrue(d["expandtab"])
        self.assertFalse(d["smartindent"])
        self.assertFalse(d["cindent"])
        self.assertTrue(d["ignorecase"])
        self.assertTrue(d["smartcase"])
        self.assertTrue(d["hlsearch"])
        self.assertEqual(d["clipboard"], "")
        self.assertEqual(d["inccommand"], "split")
        self.assertTrue(d["confirm"])
        self.assertEqual(d["timeoutlen"], 400)
        self.assertEqual(d["updatetime"], 400)
        self.assertTrue(d["undofile"])
        self.assertTrue(d["autoread"])
        self.assertEqual(
            d["diffopt"],
            "internal,filler,closeoff,algorithm:histogram,indent-heuristic,linematch:60",
        )
        self.assertEqual(d["diag_virtual_text"], {"prefix": "\u25cf", "source": "if_many"})
        self.assertTrue(d["diag_severity_sort"])
        self.assertFalse(d["diag_update_in_insert"])
        self.assertFalse(d["diag_virtual_lines"])
        self.assertEqual(d["diag_underline_min"], d["warn_sev"])
        self.assertEqual(d["diag_float"], {"border": "rounded", "source": "if_many"})
        self.assertEqual(
            d["diag_signs"],
            {
                "error": "\U000f015a ",
                "warn": "\U000f002a ",
                "info": "\U000f02fd ",
                "hint": "\U000f0336 ",
            },
        )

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

            -- Entering small normal file in the SAME window restores laststatus=3, cursorline, relativenumber!
            vim.cmd.edit({str(small)!r})
            local small_state = {{
              laststatus = vim.o.laststatus,
              cursorline = vim.wo.cursorline,
              relativenumber = vim.wo.relativenumber,
            }}

            return {{
              exact_is_big = exact_is_big,
              big_state = big_state,
              old_timer_closed = old_timer_closed,
              ls_after_reload_in_big = ls_after_reload_in_big,
              ls_on_nofile = ls_on_nofile,
              small_state = small_state,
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
        self.assertEqual(d["small_state"]["laststatus"], 3)
        self.assertTrue(d["small_state"]["cursorline"])
        self.assertTrue(d["small_state"]["relativenumber"])
        self.assertEqual(d["mp_calls"][-1], "on")
        big_msgs = [m for m in d["msgs"] if "Big file mode" in m["msg"]]
        self.assertEqual(len(big_msgs), 1)
        self.assertEqual(big_msgs[0]["level"], 3)

    def test_checktime_reloads_external_edit_and_skips_non_real_or_cmdline(self) -> None:
        watched = self.iso.root / "external.txt"
        watched.write_text("v1\n", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            require("core.options")
            local path = {str(watched)!r}
            local function write_ext(text, bump)
              local f = assert(io.open(path, "w"))
              f:write(text)
              f:close()
              local t = os.time() + bump
              vim.uv.fs_utime(path, t, t)
            end

            vim.cmd.edit(path)
            local buf = vim.api.nvim_get_current_buf()

            -- BufEnter reloads externally modified file
            write_ext("v2_bufenter\\n", 2)
            vim.api.nvim_exec_autocmds("BufEnter", {{ buffer = buf }})
            local line_after_bufenter = vim.api.nvim_buf_get_lines(buf, 0, 1, false)[1]

            -- FocusGained reloads externally modified file
            write_ext("v3_focusgained\\n", 4)
            vim.api.nvim_exec_autocmds("FocusGained", {{ buffer = buf }})
            local line_after_focus = vim.api.nvim_buf_get_lines(buf, 0, 1, false)[1]

            -- mode() == "c" skips checktime
            write_ext("v4_cmdmode\\n", 6)
            local orig_mode = vim.fn.mode
            vim.fn.mode = function() return "c" end
            vim.api.nvim_exec_autocmds("FocusGained", {{ buffer = buf }})
            local line_during_cmd = vim.api.nvim_buf_get_lines(buf, 0, 1, false)[1]
            vim.fn.mode = orig_mode

            -- Spy on vim.cmd.checktime to verify unnamed and nofile buffers are skipped
            local checktime_calls = 0
            rawset(vim.cmd, "checktime", function() checktime_calls = checktime_calls + 1 end)

            local b_unnamed = vim.api.nvim_create_buf(true, false)
            vim.api.nvim_exec_autocmds("BufEnter", {{ buffer = b_unnamed }})
            vim.api.nvim_exec_autocmds("FocusGained", {{ buffer = b_unnamed }})

            local b_nofile = vim.api.nvim_create_buf(false, true)
            vim.bo[b_nofile].buftype = "nofile"
            vim.api.nvim_buf_set_name(b_nofile, path .. ".scratch")
            vim.api.nvim_exec_autocmds("BufEnter", {{ buffer = b_nofile }})
            vim.api.nvim_exec_autocmds("FocusGained", {{ buffer = b_nofile }})

            vim.fn.mode = function() return "c" end
            vim.api.nvim_exec_autocmds("BufEnter", {{ buffer = buf }})
            vim.fn.mode = orig_mode

            local skipped_calls = checktime_calls
            rawset(vim.cmd, "checktime", nil)

            return {{
              line_after_bufenter = line_after_bufenter,
              line_after_focus = line_after_focus,
              line_during_cmd = line_during_cmd,
              skipped_calls = skipped_calls,
            }}
            """
        )
        d = res.data
        self.assertEqual(d["line_after_bufenter"], "v2_bufenter")
        self.assertEqual(d["line_after_focus"], "v3_focusgained")
        self.assertEqual(d["line_during_cmd"], "v3_focusgained")
        self.assertEqual(d["skipped_calls"], 0)

    def test_focuslost_and_vimsuspend_autosave_all(self) -> None:
        fa = self.iso.root / "buf_a.txt"
        fb = self.iso.root / "buf_b.txt"
        funloaded = self.iso.root / "unloaded.txt"
        fnofile = self.iso.root / "nofile_all.txt"
        fa.write_text("a0\n", encoding="utf-8")
        fb.write_text("b0\n", encoding="utf-8")
        funloaded.write_text("u0\n", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            local msgs = _T.capture_notify()
            require("core.options")

            -- Open both real files in splits while unmodified so BufLeave doesn't autosave early
            vim.cmd.edit({str(fa)!r})
            local ba = vim.api.nvim_get_current_buf()
            vim.cmd.split({str(fb)!r})
            local bb = vim.api.nvim_get_current_buf()

            -- Unloaded buffer + unnamed modified buffer + named nofile & acwrite buffers
            local bu = vim.fn.bufadd({str(funloaded)!r})
            local b_unnamed = vim.api.nvim_create_buf(true, false)
            vim.api.nvim_buf_set_lines(b_unnamed, 0, -1, false, {{ "unnamed_edit" }})
            local b_nofile = vim.api.nvim_create_buf(false, true)
            vim.bo[b_nofile].buftype = "nofile"
            vim.api.nvim_buf_set_name(b_nofile, {str(fnofile)!r})
            vim.api.nvim_buf_set_lines(b_nofile, 0, -1, false, {{ "nofile_edit" }})
            local b_acwrite = vim.api.nvim_create_buf(true, false)
            vim.bo[b_acwrite].buftype = "acwrite"
            vim.api.nvim_buf_set_name(b_acwrite, {str(fnofile)!r} .. ".acwrite")
            vim.api.nvim_buf_set_lines(b_acwrite, 0, -1, false, {{ "acwrite_edit" }})

            -- Edit both loaded real buffers simultaneously, trigger FocusLost
            vim.api.nvim_buf_set_lines(ba, 0, -1, false, {{ "a_focuslost" }})
            vim.api.nvim_buf_set_lines(bb, 0, -1, false, {{ "b_focuslost" }})
            vim.api.nvim_exec_autocmds("FocusLost", {{}})
            local fl_a_mod = vim.bo[ba].modified
            local fl_b_mod = vim.bo[bb].modified
            local fl_u_loaded = vim.api.nvim_buf_is_loaded(bu)
            local fl_unnamed_mod = vim.bo[b_unnamed].modified
            local fl_acwrite_mod = vim.bo[b_acwrite].modified

            -- Edit both again, trigger VimSuspend
            vim.api.nvim_buf_set_lines(ba, 0, -1, false, {{ "a_suspend" }})
            vim.api.nvim_buf_set_lines(bb, 0, -1, false, {{ "b_suspend" }})
            vim.api.nvim_exec_autocmds("VimSuspend", {{}})
            local vs_a_mod = vim.bo[ba].modified
            local vs_b_mod = vim.bo[bb].modified

            return {{
              fl_a_mod = fl_a_mod,
              fl_b_mod = fl_b_mod,
              fl_u_loaded = fl_u_loaded,
              fl_unnamed_mod = fl_unnamed_mod,
              fl_acwrite_mod = fl_acwrite_mod,
              vs_a_mod = vs_a_mod,
              vs_b_mod = vs_b_mod,
              msgs = msgs,
            }}
            """
        )
        d = res.data
        self.assertFalse(d["fl_a_mod"])
        self.assertFalse(d["fl_b_mod"])
        self.assertFalse(d["fl_u_loaded"])
        self.assertTrue(d["fl_unnamed_mod"])
        self.assertTrue(d["fl_acwrite_mod"])
        self.assertFalse(d["vs_a_mod"])
        self.assertFalse(d["vs_b_mod"])
        self.assertEqual(d["msgs"], [])
        self.assertEqual(fa.read_text(encoding="utf-8"), "a_suspend\n")
        self.assertEqual(fb.read_text(encoding="utf-8"), "b_suspend\n")
        self.assertEqual(funloaded.read_text(encoding="utf-8"), "u0\n")
        self.assertFalse(fnofile.exists())

    def test_autosave_debounce_guards_and_write_error_recovery(self) -> None:
        f1 = self.iso.root / "autosave.txt"
        f1.write_text("v1\n", encoding="utf-8")
        ro_file = self.iso.root / "ro.txt"
        ro_file.write_text("orig\n", encoding="utf-8")
        nomod_file = self.iso.root / "nomod.txt"
        nomod_file.write_text("nomod_orig\n", encoding="utf-8")
        grown_file = self.iso.root / "grown.txt"
        grown_file.write_text("small\n", encoding="utf-8")
        marked_big = self.iso.root / "marked_big.txt"
        marked_big.write_text("marked_orig\n", encoding="utf-8")
        nofile_target = self.iso.root / "nofile_guard.txt"
        missing_parent = self.iso.root / "gone_dir" / "fail.txt"

        res = self.runner.run_lua(
            f"""
            local msgs = _T.capture_notify()
            local opts = require("core.options")
            opts.autosave_delay = 20

            local saw_autosaving = false
            local saved_snapshots = {{}}
            vim.api.nvim_create_autocmd("BufWritePre", {{
              callback = function(a)
                if vim.b[a.buf].autosaving then
                  saw_autosaving = true
                  table.insert(saved_snapshots, vim.api.nvim_buf_get_lines(a.buf, 0, 1, false)[1])
                end
              end,
            }})

            -- 1. TextChanged debounce autosave
            vim.cmd.edit({str(f1)!r})
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "v2" }})
            vim.api.nvim_exec_autocmds("TextChanged", {{ buffer = 0 }})
            local saved = _T.wait(function() return not vim.bo.modified end, 1500)
            local autosaving_after = vim.b.autosaving

            -- 2. InsertLeave trigger + mode filter ("i" and "c" skip autosave)
            local orig_get_mode = vim.api.nvim_get_mode
            vim.api.nvim_get_mode = function() return {{ mode = "i", blocking = false }} end
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "v_insert_skip" }})
            vim.api.nvim_exec_autocmds("TextChanged", {{ buffer = 0 }})
            vim.wait(70)
            local insert_mode_skipped = vim.bo.modified

            vim.api.nvim_get_mode = function() return {{ mode = "c", blocking = false }} end
            vim.api.nvim_exec_autocmds("InsertLeave", {{ buffer = 0 }})
            vim.wait(70)
            local cmd_mode_skipped = vim.bo.modified

            vim.api.nvim_get_mode = orig_get_mode
            vim.api.nvim_exec_autocmds("InsertLeave", {{ buffer = 0 }})
            local insertleave_saved = _T.wait(function() return not vim.bo.modified end, 1500)

            -- 3. Debounce reset on consecutive edits (delay=180ms: edit1, wait 100ms, edit2, wait 100ms -> still unsaved)
            saved_snapshots = {{}}
            opts.autosave_delay = 180
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "debounce_1" }})
            vim.api.nvim_exec_autocmds("TextChanged", {{ buffer = 0 }})
            vim.wait(100)
            local unsaved_mid1 = vim.bo.modified
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "debounce_2" }})
            vim.api.nvim_exec_autocmds("TextChanged", {{ buffer = 0 }})
            vim.wait(100)
            local unsaved_after_reset = vim.bo.modified
            local debounce_saved = _T.wait(function() return not vim.bo.modified end, 1500)
            local debounce_snaps = vim.deepcopy(saved_snapshots)
            opts.autosave_delay = 20

            -- 4. Readonly buffer must NOT autosave on BufLeave
            vim.cmd.edit({str(ro_file)!r})
            vim.bo.readonly = true
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "ro_edit" }})
            vim.api.nvim_exec_autocmds("BufLeave", {{ buffer = 0 }})
            local ro_still_mod = vim.bo.modified

            -- 5. Non-modifiable buffer must NOT autosave on BufLeave
            vim.cmd.edit({str(nomod_file)!r})
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "nomod_edit" }})
            vim.bo.modifiable = false
            vim.api.nvim_exec_autocmds("BufLeave", {{ buffer = 0 }})
            local nomod_still_mod = vim.bo.modified

            -- 6. In-memory buffer growing > 500KB must NOT autosave on BufLeave
            vim.cmd.edit({str(grown_file)!r})
            local big_line = string.rep("x", 1024)
            local lines = {{}}
            for i = 1, 510 do lines[i] = big_line end
            vim.api.nvim_buf_set_lines(0, 0, -1, false, lines)
            vim.api.nvim_exec_autocmds("BufLeave", {{ buffer = 0 }})
            local grown_still_mod = vim.bo.modified

            -- 7. M.is_big(buf) == true must NOT autosave even if content is small
            vim.cmd.edit({str(marked_big)!r})
            vim.b.bigfile = true
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "small_edit" }})
            vim.api.nvim_exec_autocmds("BufLeave", {{ buffer = 0 }})
            local marked_big_still_mod = vim.bo.modified

            -- 8. Unnamed, nofile, and acwrite buffers must NOT autosave or notify errors on BufLeave
            local err_before_nonreal = #msgs
            local b_unnamed = vim.api.nvim_create_buf(true, false)
            vim.api.nvim_buf_set_lines(b_unnamed, 0, -1, false, {{ "u" }})
            vim.api.nvim_exec_autocmds("BufLeave", {{ buffer = b_unnamed }})
            local b_nofile = vim.api.nvim_create_buf(false, true)
            vim.bo[b_nofile].buftype = "nofile"
            vim.api.nvim_buf_set_name(b_nofile, {str(nofile_target)!r})
            vim.api.nvim_buf_set_lines(b_nofile, 0, -1, false, {{ "nf" }})
            vim.api.nvim_exec_autocmds("BufLeave", {{ buffer = b_nofile }})
            local b_acwrite = vim.api.nvim_create_buf(true, false)
            vim.bo[b_acwrite].buftype = "acwrite"
            vim.api.nvim_buf_set_name(b_acwrite, {str(nofile_target)!r} .. ".acwrite")
            vim.api.nvim_buf_set_lines(b_acwrite, 0, -1, false, {{ "aw" }})
            vim.api.nvim_exec_autocmds("BufLeave", {{ buffer = b_acwrite }})
            local nonreal_ok = (
              vim.bo[b_unnamed].modified
              and vim.bo[b_acwrite].modified
              and #msgs == err_before_nonreal
            )

            -- 9. Write failure notifies stripped error ("Autosave failed for", no "stack traceback") & restores confirm
            vim.cmd.edit({str(missing_parent)!r})
            vim.api.nvim_buf_set_lines(0, 0, -1, false, {{ "cant_write" }})
            vim.api.nvim_exec_autocmds("BufLeave", {{ buffer = 0 }})
            local confirm_after = vim.o.confirm
            local fail_autosaving = vim.b.autosaving

            return {{
              saved = saved,
              saw_autosaving = saw_autosaving,
              autosaving_after = autosaving_after,
              insert_mode_skipped = insert_mode_skipped,
              cmd_mode_skipped = cmd_mode_skipped,
              insertleave_saved = insertleave_saved,
              unsaved_mid1 = unsaved_mid1,
              unsaved_after_reset = unsaved_after_reset,
              debounce_saved = debounce_saved,
              debounce_snaps = debounce_snaps,
              ro_still_mod = ro_still_mod,
              nomod_still_mod = nomod_still_mod,
              grown_still_mod = grown_still_mod,
              marked_big_still_mod = marked_big_still_mod,
              nonreal_ok = nonreal_ok,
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
        self.assertTrue(d["insert_mode_skipped"])
        self.assertTrue(d["cmd_mode_skipped"])
        self.assertTrue(d["insertleave_saved"])
        self.assertTrue(d["unsaved_mid1"])
        self.assertTrue(d["unsaved_after_reset"])
        self.assertTrue(d["debounce_saved"])
        self.assertEqual(d["debounce_snaps"], ["debounce_2"])
        self.assertEqual(f1.read_text(encoding="utf-8"), "debounce_2\n")
        self.assertTrue(d["ro_still_mod"])
        self.assertEqual(ro_file.read_text(encoding="utf-8"), "orig\n")
        self.assertTrue(d["nomod_still_mod"])
        self.assertEqual(nomod_file.read_text(encoding="utf-8"), "nomod_orig\n")
        self.assertTrue(d["grown_still_mod"])
        self.assertEqual(grown_file.read_text(encoding="utf-8"), "small\n")
        self.assertTrue(d["marked_big_still_mod"])
        self.assertEqual(marked_big.read_text(encoding="utf-8"), "marked_orig\n")
        self.assertTrue(d["nonreal_ok"])
        self.assertFalse(nofile_target.exists())
        self.assertTrue(d["confirm_after"])
        self.assertIsNone(d.get("fail_autosaving"))
        err_msgs = [m for m in d["msgs"] if m["level"] == 4]
        self.assertEqual(len(err_msgs), 1)
        self.assertIn("Autosave failed for", err_msgs[0]["msg"])
        self.assertNotIn("stack traceback", err_msgs[0]["msg"])

    def test_cursorhold_diagnostic_float_ignores_ambient_and_blocks_on_cursor_float(self) -> None:
        res = self.runner.run_lua(
            """
            require("core.options")
            local ns = vim.api.nvim_create_namespace("test_diag")
            local main_win = vim.api.nvim_get_current_win()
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
              relative = "win", win = main_win, row = 0, col = 0, width = 5, height = 5, focusable = false,
            })

            local function count_floats(exclude)
              local c = 0
              for _, w in ipairs(vim.api.nvim_tabpage_list_wins(0)) do
                if not exclude[w] and vim.api.nvim_win_get_config(w).relative ~= "" then
                  c = c + 1
                end
              end
              return c
            end
            local function close_extra_floats(keep)
              for _, w in ipairs(vim.api.nvim_tabpage_list_wins(0)) do
                if not keep[w] and vim.api.nvim_win_get_config(w).relative ~= "" then
                  vim.api.nvim_win_close(w, true)
                end
              end
            end

            local base_keep = { [amb_win] = true, [mm_win] = true }

            -- 1. Non-normal modes ("v" and "i") must block diagnostic hover
            local orig_mode = vim.fn.mode
            vim.fn.mode = function() return "v" end
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            local after_visual = count_floats(base_keep)
            vim.fn.mode = function() return "i" end
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            local after_insert = count_floats(base_keep)
            vim.fn.mode = orig_mode

            -- 2. Inside a floating window must block diagnostic hover
            local inside_float_win = vim.api.nvim_open_win(buf, true, {
              relative = "editor", row = 2, col = 2, width = 20, height = 3, focusable = true,
            })
            local keep_with_inside = { [amb_win] = true, [mm_win] = true, [inside_float_win] = true }
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            local after_in_float = count_floats(keep_with_inside)
            vim.api.nvim_win_close(inside_float_win, true)
            vim.api.nvim_set_current_win(main_win)

            -- 3. Ambient floats must NOT block diagnostic hover
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            local after_first = count_floats(base_keep)

            -- 4. Re-firing CursorHold while diagnostic float open must NOT stack a second float
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            local after_second = count_floats(base_keep)

            -- 5. Close diagnostic float; focusable float on a DIFFERENT split must NOT block current split
            close_extra_floats(base_keep)
            vim.cmd.vsplit()
            local other_win = vim.api.nvim_get_current_win()
            local other_float_buf = vim.api.nvim_create_buf(false, true)
            local other_float_win = vim.api.nvim_open_win(other_float_buf, false, {
              relative = "win", win = other_win, row = 0, col = 0, width = 8, height = 2, focusable = true,
            })
            vim.api.nvim_set_current_win(main_win)
            local keep_with_other = { [amb_win] = true, [mm_win] = true, [other_float_win] = true }
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            local after_other_split_float = count_floats(keep_with_other)
            close_extra_floats(base_keep)
            vim.api.nvim_win_close(other_win, true)
            vim.api.nvim_set_current_win(main_win)

            -- 6. External cursor float on current window (simulates LSP K) MUST block
            local ext_buf = vim.api.nvim_create_buf(false, true)
            local ext_win = vim.api.nvim_open_win(ext_buf, false, {
              relative = "cursor", row = 1, col = 0, width = 10, height = 2,
            })
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            local after_ext_cursor = count_floats(base_keep)

            vim.api.nvim_win_close(ext_win, true)
            vim.api.nvim_win_close(amb_win, true)
            vim.api.nvim_win_close(mm_win, true)
            return {
              after_visual = after_visual,
              after_insert = after_insert,
              after_in_float = after_in_float,
              after_first = after_first,
              after_second = after_second,
              after_other_split_float = after_other_split_float,
              after_ext_cursor = after_ext_cursor,
            }
            """
        )
        d = res.data
        self.assertEqual(d["after_visual"], 0)
        self.assertEqual(d["after_insert"], 0)
        self.assertEqual(d["after_in_float"], 0)
        self.assertEqual(d["after_first"], 1)
        self.assertEqual(d["after_second"], 1)
        self.assertEqual(d["after_other_split_float"], 1)
        self.assertEqual(d["after_ext_cursor"], 1)


if __name__ == "__main__":
    unittest.main()
