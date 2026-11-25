"""Unit tests for core UI/nav/diff/dashboard specs under nvim/.config/nvim/lua/plugins/."""

from __future__ import annotations

import shutil
import subprocess
import unittest

from tests.common import IsolatedEnv, make_git_repo, make_jj_repo
from tests.nvim.helpers import NvimRunner, requires_nvim


@requires_nvim((0, 11))
class TestPluginsUi(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_pui_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=True)

    def test_mini_jj_source_guards_escape_async_detach_race_signs_and_sessions(self) -> None:
        git_repo = make_git_repo(self.iso.root / "g", self.iso)
        g_file = git_repo / "file_0.txt"
        plain_file = self.iso.root / "plain.txt"
        plain_file.write_text("l1\nl2\nl3\nl4\n", encoding="utf-8")
        jj_fake = self.iso.root / "jj_fake"
        (jj_fake / ".jj").mkdir(parents=True)
        tricky_file = jj_fake / 'sub\\dir' / 'a"b.txt'
        tricky_file.parent.mkdir(parents=True)
        tricky_file.write_text("hi\n", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            vim.opt.rtp:prepend({str(self.iso.data / "nvim" / "lazy" / "lazy.nvim")!r})
            local msgs = _T.capture_notify()
            require("core.options")
            local captured = {{
              diff_opts = nil,
              move_opts = nil,
              sess_opts = nil,
              pairs_ok = false,
              ref_calls = {{}},
              sys_calls = {{}},
              pending_cbs = {{}},
            }}
            local diff_data = nil
            local enabled_bufs = {{}}
            local toggled_bufs = {{}}
            local reset_calls = {{}}
            local sess_written = {{}}
            local sess_read = {{}}
            local detected = {{}}
            local exec_jj = 1

            _G.MiniDiff = {{
              set_ref_text = function(buf, txt)
                table.insert(captured.ref_calls, {{
                  buf = buf,
                  txt = txt,
                  is_empty_table = (type(txt) == "table" and next(txt) == nil),
                }})
              end,
            }}
            package.loaded["mini.diff"] = {{
              gen_source = {{ git = function() return {{ name = "git" }} end }},
              setup = function(o) captured.diff_opts = o end,
              get_buf_data = function() return diff_data end,
              enable = function(b) table.insert(enabled_bufs, b) end,
              toggle_overlay = function(b) table.insert(toggled_bufs, b) end,
              do_hunks = function(b, act, rng) table.insert(reset_calls, {{ b = b, act = act, rng = rng }}) end,
            }}
            package.loaded["mini.move"] = {{ setup = function(o) captured.move_opts = o end }}
            package.loaded["mini.pairs"] = {{ setup = function() captured.pairs_ok = true end }}
            package.loaded["mini.sessions"] = {{
              detected = detected,
              setup = function(o) captured.sess_opts = o end,
              write = function(n, o) table.insert(sess_written, {{ name = n, opts = o }}) end,
              read = function(n) table.insert(sess_read, n) end,
            }}

            vim.fn.executable = function(bin) return bin == "jj" and exec_jj or 0 end
            vim.system = function(cmd, opts, cb)
              table.insert(captured.sys_calls, {{ cmd = cmd, opts = opts }})
              table.insert(captured.pending_cbs, cb)
            end

            local spec = require("plugins.mini")
            spec.config()

            local jjs = captured.diff_opts.source[1]
            -- Guards: unnamed, non-repo (vcs==nil), git-only, bigfile, executable("jj")==0 all return false
            local unnamed_ok = jjs.attach(vim.api.nvim_get_current_buf())
            vim.cmd.edit(vim.fn.fnameescape({str(plain_file)!r}))
            local nonrepo_ok = jjs.attach(vim.api.nvim_get_current_buf())
            vim.cmd.edit(vim.fn.fnameescape({str(g_file)!r}))
            local git_ok = jjs.attach(vim.api.nvim_get_current_buf())
            vim.cmd.edit(vim.fn.fnameescape({str(tricky_file)!r}))
            local jbuf = vim.api.nvim_get_current_buf()
            vim.b[jbuf].bigfile = true
            local big_ok = jjs.attach(jbuf)
            vim.b[jbuf].bigfile = false
            exec_jj = 0
            local nojj_ok = jjs.attach(jbuf)
            exec_jj = 1

            -- Valid jj file: verify exact vim.system args & opts + \\ and " escaping in root-file:"..."
            jjs.attach(jbuf)
            local first_sys = captured.sys_calls[1]
            local augroup_name = "plugins.mini.jj." .. jbuf
            local grp_exists_attached = pcall(vim.api.nvim_get_autocmds, {{ group = augroup_name }})

            -- Regression check: detach BEFORE async callback fires -> set_ref_text MUST NOT be called!
            jjs.detach(jbuf)
            local grp_exists_detached = pcall(vim.api.nvim_get_autocmds, {{ group = augroup_name }})
            captured.pending_cbs[1]({{ code = 0, stdout = "late" }})
            vim.wait(30)
            local ref_after_detach = #captured.ref_calls

            -- Re-attach, test code == 0 -> stdout, code ~= 0 -> {{}}, BufWritePost & FocusGained refreshes
            jjs.attach(jbuf)
            captured.pending_cbs[2]({{ code = 0, stdout = "parent_text" }})
            vim.wait(30)
            local ref_while_attached = captured.ref_calls[1]

            local before_write = #captured.sys_calls
            vim.api.nvim_exec_autocmds("BufWritePost", {{ buffer = jbuf }})
            local after_write = #captured.sys_calls
            captured.pending_cbs[after_write]({{ code = 1, stdout = "ignored" }})
            vim.wait(30)
            local ref_nonzero = captured.ref_calls[2]

            vim.api.nvim_exec_autocmds("FocusGained", {{ buffer = jbuf }})
            local after_focus = #captured.sys_calls

            -- Detach deletes augroup so BufWritePost/FocusGained no longer refresh
            jjs.detach(jbuf)
            local grp_gone_after_detach2 = not pcall(vim.api.nvim_get_autocmds, {{ group = augroup_name }})
            vim.api.nvim_exec_autocmds("BufWritePost", {{ buffer = jbuf }})
            vim.api.nvim_exec_autocmds("FocusGained", {{ buffer = jbuf }})
            local after_detached_events = #captured.sys_calls

            -- Invalid-buf race: re-attach then wipe buffer WITHOUT calling detach -> callback must not call set_ref_text
            jjs.attach(jbuf)
            local wipe_cb = captured.pending_cbs[#captured.pending_cbs]
            vim.api.nvim_buf_delete(jbuf, {{ force = true }})
            local ref_before_wipe_cb = #captured.ref_calls
            wipe_cb({{ code = 0, stdout = "ghost" }})
            vim.wait(30)
            local ref_after_wipe_cb = #captured.ref_calls

            -- plain_signs links all 3 MiniDiffSign{{Add,Change,Delete}} -> SignColumn and re-links on ColorScheme
            local function sign_links()
              return {{
                Add = vim.api.nvim_get_hl(0, {{ name = "MiniDiffSignAdd" }}).link or false,
                Change = vim.api.nvim_get_hl(0, {{ name = "MiniDiffSignChange" }}).link or false,
                Delete = vim.api.nvim_get_hl(0, {{ name = "MiniDiffSignDelete" }}).link or false,
              }}
            end
            local hl_initial = sign_links()
            for _, kind in ipairs({{ "Add", "Change", "Delete" }}) do
              vim.api.nvim_set_hl(0, "MiniDiffSign" .. kind, {{ fg = 0xff0000 }})
            end
            local hl_clobbered = sign_links()
            vim.api.nvim_exec_autocmds("ColorScheme", {{}})
            local hl_after_cs = sign_links()

            -- <leader>vo / <leader>vu keymaps (with cursor on line 3)
            vim.cmd.edit(vim.fn.fnameescape({str(plain_file)!r}))
            vim.api.nvim_win_set_cursor(0, {{ 3, 0 }})
            local function km(lhs)
              for _, m in ipairs(vim.api.nvim_get_keymap("n")) do
                if m.lhs == lhs then return m.callback end
              end
            end
            km(" vo")()
            diff_data = {{}}
            km(" vo")()
            km(" vu")()

            -- Sessions:
            -- 1. Headless VimLeavePre does NOT write even with a real file open
            vim.api.nvim_exec_autocmds("VimLeavePre", {{}})
            local written_headless = #sess_written

            vim.api.nvim_list_uis = function() return {{ {{}} }} end

            -- 2. UI VimLeavePre skips write when has_real_files() == false (only unnamed, unlisted, nofile)
            vim.cmd("enew!")
            local keep_unnamed = vim.api.nvim_get_current_buf()
            for _, b in ipairs(vim.api.nvim_list_bufs()) do
              if b ~= keep_unnamed then
                pcall(vim.api.nvim_buf_delete, b, {{ force = true }})
              end
            end
            local unlisted = vim.api.nvim_create_buf(false, false)
            vim.api.nvim_buf_set_name(unlisted, "/tmp/unlisted_session_check.txt")
            local nf = vim.api.nvim_create_buf(true, true)
            vim.bo[nf].buftype = "nofile"
            vim.api.nvim_buf_set_name(nf, "/tmp/nofile_session_check.txt")
            vim.api.nvim_exec_autocmds("VimLeavePre", {{}})
            local written_no_real_files = #sess_written

            -- 3. UI VimLeavePre skips write when vim.v.this_session ~= ""
            vim.cmd.edit(vim.fn.fnameescape({str(plain_file)!r}))
            vim.v.this_session = "/tmp/existing_session.vim"
            vim.api.nvim_exec_autocmds("VimLeavePre", {{}})
            local written_active_session = #sess_written

            -- 4. UI VimLeavePre writes escaped cwd name with {{ verbose = false }} when ready
            vim.v.this_session = ""
            vim.api.nvim_exec_autocmds("VimLeavePre", {{}})

            -- _G.restore_current_workspace_session: warn if absent, read if present
            _G.restore_current_workspace_session()
            local expected_name = vim.fn.getcwd():gsub("[/\\\\:]", "%%")
            detected[expected_name] = true
            _G.restore_current_workspace_session()

            return {{
              unnamed_ok = unnamed_ok,
              nonrepo_ok = nonrepo_ok,
              git_ok = git_ok,
              big_ok = big_ok,
              nojj_ok = nojj_ok,
              first_sys = first_sys,
              grp_exists_attached = grp_exists_attached,
              grp_exists_detached = grp_exists_detached,
              ref_after_detach = ref_after_detach,
              ref_while_attached = ref_while_attached,
              before_write = before_write,
              after_write = after_write,
              ref_nonzero = ref_nonzero,
              after_focus = after_focus,
              grp_gone_after_detach2 = grp_gone_after_detach2,
              after_detached_events = after_detached_events,
              ref_before_wipe_cb = ref_before_wipe_cb,
              ref_after_wipe_cb = ref_after_wipe_cb,
              hl_initial = hl_initial,
              hl_clobbered = hl_clobbered,
              hl_after_cs = hl_after_cs,
              enabled_count = #enabled_bufs,
              toggled_count = #toggled_bufs,
              reset_calls = reset_calls,
              pairs_ok = captured.pairs_ok,
              sess_opts = captured.sess_opts,
              move_mappings = captured.move_opts.mappings,
              diff_view = captured.diff_opts.view,
              diff_mappings = captured.diff_opts.mappings,
              diff_source_1_name = captured.diff_opts.source[1].name,
              diff_source_2 = captured.diff_opts.source[2],
              written_headless = written_headless,
              written_no_real_files = written_no_real_files,
              written_active_session = written_active_session,
              sess_written = sess_written,
              sess_read = sess_read,
              expected_name = expected_name,
              msgs = msgs,
            }}
            """
        )
        d = res.data
        self.assertFalse(d["unnamed_ok"])
        self.assertFalse(d["nonrepo_ok"])
        self.assertFalse(d["git_ok"])
        self.assertFalse(d["big_ok"])
        self.assertFalse(d["nojj_ok"])
        self.assertEqual(
            d["first_sys"]["cmd"],
            [
                "jj",
                "file",
                "show",
                "--ignore-working-copy",
                "-r",
                "@-",
                'root-file:"sub\\\\dir/a\\"b.txt"',
            ],
        )
        self.assertEqual(d["first_sys"]["opts"], {"cwd": str(jj_fake), "text": True})
        self.assertTrue(d["grp_exists_attached"])
        self.assertFalse(d["grp_exists_detached"])
        self.assertEqual(d["ref_after_detach"], 0)
        self.assertEqual(d["ref_while_attached"]["txt"], "parent_text")
        self.assertEqual(d["after_write"], d["before_write"] + 1)
        self.assertTrue(d["ref_nonzero"]["is_empty_table"])
        self.assertEqual(d["after_focus"], d["after_write"] + 1)
        self.assertTrue(d["grp_gone_after_detach2"])
        self.assertEqual(d["after_detached_events"], d["after_focus"])
        self.assertEqual(d["ref_after_wipe_cb"], d["ref_before_wipe_cb"])
        self.assertEqual(d["hl_initial"], {"Add": "SignColumn", "Change": "SignColumn", "Delete": "SignColumn"})
        self.assertEqual(d["hl_clobbered"], {"Add": False, "Change": False, "Delete": False})
        self.assertEqual(d["hl_after_cs"], {"Add": "SignColumn", "Change": "SignColumn", "Delete": "SignColumn"})
        self.assertEqual(d["enabled_count"], 1)
        self.assertEqual(d["toggled_count"], 2)
        self.assertEqual(d["reset_calls"], [{"b": 0, "act": "reset", "rng": {"line_start": 3, "line_end": 3}}])
        self.assertTrue(d["pairs_ok"])
        self.assertEqual(d["sess_opts"], {"autoread": False, "autowrite": False, "file": ""})
        self.assertEqual(
            d["move_mappings"],
            {
                "left": "",
                "right": "",
                "down": "<M-Down>",
                "up": "<M-Up>",
                "line_left": "",
                "line_right": "",
                "line_down": "<M-Down>",
                "line_up": "<M-Up>",
            },
        )
        self.assertEqual(d["diff_view"], {"style": "sign", "signs": {"add": "+", "change": "!", "delete": "-"}})
        self.assertEqual(d["diff_mappings"], {"apply": "", "reset": "", "textobject": "<leader>vh"})
        self.assertEqual(d["diff_source_1_name"], "jj")
        self.assertEqual(d["diff_source_2"], {"name": "git"})
        self.assertEqual(d["written_headless"], 0)
        self.assertEqual(d["written_no_real_files"], 0)
        self.assertEqual(d["written_active_session"], 0)
        self.assertEqual(d["sess_written"], [{"name": d["expected_name"], "opts": {"verbose": False}}])
        self.assertEqual(d["sess_read"], [d["expected_name"]])
        self.assertTrue(any("No session found for workspace" in m["msg"] for m in d["msgs"]))

    def test_lualine_diff_path_guards_ttl_cache_and_missing_jj_fallback(self) -> None:
        coloc_repo = self.iso.root / "coloc_ll"
        (coloc_repo / ".jj").mkdir(parents=True)
        (coloc_repo / ".git").mkdir(parents=True)
        jj_file = coloc_repo / "hello.lua"
        jj_file.write_text("return 1\n", encoding="utf-8")
        jj_nofile_path = coloc_repo / "scratch.lua"

        git_repo = self.iso.root / "pure_git"
        (git_repo / ".git").mkdir(parents=True)
        git_file = git_repo / "g.lua"
        git_file.write_text("return 2\n", encoding="utf-8")

        non_repo = self.iso.root / "non_repo"
        non_repo.mkdir(parents=True)
        plain_file = non_repo / "plain.lua"
        plain_file.write_text("return 3\n", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            require("core.options")
            local exec_jj = 1
            local now_ms = 10000
            local sys_calls = {{}}
            local pending_cbs = {{}}

            vim.fn.executable = function(bin) return bin == "jj" and exec_jj or 0 end
            vim.uv.hrtime = function() return now_ms * 1e6 end
            vim.system = function(cmd, opts, cb)
              table.insert(sys_calls, {{ cmd = cmd, opts = opts }})
              table.insert(pending_cbs, cb)
            end

            local spec = require("plugins.lualine")
            spec.init()
            local jj_comp = spec.opts.sections.lualine_b[1]
            local git_comp = spec.opts.sections.lualine_b[2]
            local diff_comp = spec.opts.sections.lualine_b[3]
            local path_comp = spec.opts.sections.lualine_c[1]

            -- 1. jj_root() guards: unnamed, pure git, non-repo, named nofile in jj repo, invalid buf
            local unnamed_jj = jj_comp.cond()
            local unnamed_git = git_comp.cond()
            local unnamed_path = path_comp[1]()

            vim.cmd.edit({str(git_file)!r})
            local pure_git_jj = jj_comp.cond()
            local pure_git_git = git_comp.cond()

            vim.cmd.edit({str(plain_file)!r})
            local nonrepo_jj = jj_comp.cond()
            local nonrepo_git = git_comp.cond()

            local nf = vim.api.nvim_create_buf(false, true)
            vim.bo[nf].buftype = "nofile"
            vim.api.nvim_buf_set_name(nf, {str(jj_nofile_path)!r})
            vim.api.nvim_set_current_buf(nf)
            local nofile_jj = jj_comp.cond()
            local nofile_git = git_comp.cond()

            local wiped = vim.api.nvim_create_buf(false, true)
            vim.api.nvim_buf_delete(wiped, {{ force = true }})
            local bufenter_ac = vim.api.nvim_get_autocmds({{ group = "plugins.lualine.jj", event = "BufEnter" }})[1]
            local invalid_ok = pcall(bufenter_ac.callback, {{ buf = wiped }})
            local calls_after_guards = #sys_calls

            -- 2. Missing jj in colocated repo -> falls back to git branch
            vim.cmd.edit({str(jj_file)!r})
            local jbuf = vim.api.nvim_get_current_buf()
            local calls_initial = #sys_calls
            local first_sys = sys_calls[1]
            local in_jj_coloc = jj_comp.cond()
            local in_git_coloc = git_comp.cond()

            exec_jj = 0
            local missing_jj_jj = jj_comp.cond()
            local missing_jj_git = git_comp.cond()
            vim.api.nvim_exec_autocmds("FocusGained", {{ buffer = jbuf }})
            local calls_missing_jj = #sys_calls
            exec_jj = 1

            -- 3. diff_source, lualine_c path display, bigfile guard
            local diff_nil = diff_comp.source()
            vim.b.minidiff_summary = {{ add = 2, change = 3, delete = 4 }}
            local diff_mapped = diff_comp.source()
            local path_str = path_comp[1]()

            vim.b.bigfile = true
            local in_jj_big = jj_comp.cond()
            local in_git_big = git_comp.cond()
            vim.api.nvim_exec_autocmds("FocusGained", {{ buffer = jbuf }})
            local calls_big = #sys_calls
            vim.b.bigfile = false

            -- 4. Stubbed TTL cache (JJ_TTL_MS = 5000), force refresh (FocusGained / BufWritePost), expiry, non-zero retry
            pending_cbs[1]({{ code = 0, stdout = "abcd1234\\n" }})
            vim.wait(20)
            local lbl_1 = jj_comp[1]()

            -- Within TTL (4999ms): BufEnter throttled
            now_ms = 14999
            vim.api.nvim_exec_autocmds("BufEnter", {{ buffer = jbuf }})
            local calls_throttled = #sys_calls

            -- FocusGained bypasses TTL
            vim.api.nvim_exec_autocmds("FocusGained", {{ buffer = jbuf }})
            local calls_focus = #sys_calls
            pending_cbs[calls_focus]({{ code = 0, stdout = "bm1\\n" }})
            vim.wait(20)
            local lbl_focus = jj_comp[1]()

            -- BufWritePost bypasses TTL
            now_ms = 15099
            vim.api.nvim_exec_autocmds("BufWritePost", {{ buffer = jbuf }})
            local calls_write = #sys_calls
            pending_cbs[calls_write]({{ code = 0, stdout = "bm1 bm2\\n" }})
            vim.wait(20)
            local lbl_write = jj_comp[1]()

            -- Still within TTL from 15099 (4999ms elapsed -> 20098): throttled
            now_ms = 20098
            vim.api.nvim_exec_autocmds("BufEnter", {{ buffer = jbuf }})
            local calls_before_expiry = #sys_calls

            -- At TTL boundary (5000ms elapsed -> 20099): refreshes
            now_ms = 20099
            vim.api.nvim_exec_autocmds("BufEnter", {{ buffer = jbuf }})
            local calls_after_expiry = #sys_calls

            -- Non-zero exit resets jj_updated_at[root] for immediate retry (delta = 0ms) without clobbering label
            pending_cbs[calls_after_expiry]({{ code = 1, stdout = "" }})
            vim.wait(20)
            local lbl_after_fail = jj_comp[1]()
            vim.api.nvim_exec_autocmds("BufEnter", {{ buffer = jbuf }})
            local calls_retry = #sys_calls
            pending_cbs[calls_retry]({{ code = 0, stdout = "recovered\\n" }})
            vim.wait(20)
            local lbl_recovered = jj_comp[1]()

            return {{
              unnamed_jj = unnamed_jj,
              unnamed_git = unnamed_git,
              unnamed_path = unnamed_path,
              pure_git_jj = pure_git_jj,
              pure_git_git = pure_git_git,
              nonrepo_jj = nonrepo_jj,
              nonrepo_git = nonrepo_git,
              nofile_jj = nofile_jj,
              nofile_git = nofile_git,
              invalid_ok = invalid_ok,
              calls_after_guards = calls_after_guards,
              calls_initial = calls_initial,
              first_sys = first_sys,
              in_jj_coloc = in_jj_coloc,
              in_git_coloc = in_git_coloc,
              missing_jj_jj = missing_jj_jj,
              missing_jj_git = missing_jj_git,
              calls_missing_jj = calls_missing_jj,
              diff_nil = diff_nil,
              diff_mapped = diff_mapped,
              path_str = path_str,
              in_jj_big = in_jj_big,
              in_git_big = in_git_big,
              calls_big = calls_big,
              lbl_1 = lbl_1,
              calls_throttled = calls_throttled,
              calls_focus = calls_focus,
              lbl_focus = lbl_focus,
              calls_write = calls_write,
              lbl_write = lbl_write,
              calls_before_expiry = calls_before_expiry,
              calls_after_expiry = calls_after_expiry,
              lbl_after_fail = lbl_after_fail,
              calls_retry = calls_retry,
              lbl_recovered = lbl_recovered,
              theme = spec.opts.options.theme,
              globalstatus = spec.opts.options.globalstatus,
            }}
            """
        )
        d = res.data
        self.assertFalse(d["unnamed_jj"])
        self.assertTrue(d["unnamed_git"])
        self.assertEqual(d["unnamed_path"], "[No Name]")
        self.assertFalse(d["pure_git_jj"])
        self.assertTrue(d["pure_git_git"])
        self.assertFalse(d["nonrepo_jj"])
        self.assertTrue(d["nonrepo_git"])
        self.assertFalse(d["nofile_jj"])
        self.assertTrue(d["nofile_git"])
        self.assertTrue(d["invalid_ok"])
        self.assertEqual(d["calls_after_guards"], 0)
        self.assertEqual(d["calls_initial"], 1)
        self.assertEqual(
            d["first_sys"]["cmd"],
            [
                "jj",
                "log",
                "--ignore-working-copy",
                "--no-graph",
                "--color=never",
                "-r",
                "@",
                "-T",
                'if(bookmarks, bookmarks.join(" "), change_id.short(8))',
            ],
        )
        self.assertEqual(d["first_sys"]["opts"], {"cwd": str(coloc_repo), "text": True})
        self.assertTrue(d["in_jj_coloc"])
        self.assertFalse(d["in_git_coloc"])
        self.assertFalse(d["missing_jj_jj"])
        self.assertTrue(d["missing_jj_git"])
        self.assertEqual(d["calls_missing_jj"], 1)
        self.assertIsNone(d.get("diff_nil"))
        self.assertEqual(d["diff_mapped"], {"added": 2, "modified": 3, "removed": 4})
        self.assertTrue(d["path_str"].endswith("hello.lua"))
        self.assertFalse(d["in_jj_big"])
        self.assertTrue(d["in_git_big"])
        self.assertEqual(d["calls_big"], 1)
        self.assertEqual(d["lbl_1"], "abcd1234")
        self.assertEqual(d["calls_throttled"], 1)
        self.assertEqual(d["calls_focus"], 2)
        self.assertEqual(d["lbl_focus"], "bm1")
        self.assertEqual(d["calls_write"], 3)
        self.assertEqual(d["lbl_write"], "bm1 bm2")
        self.assertEqual(d["calls_before_expiry"], 3)
        self.assertEqual(d["calls_after_expiry"], 4)
        self.assertEqual(d["lbl_after_fail"], "bm1 bm2")
        self.assertEqual(d["calls_retry"], 5)
        self.assertEqual(d["lbl_recovered"], "recovered")
        self.assertEqual(d["theme"], "solarized")
        self.assertTrue(d["globalstatus"])

        # Real restricted PATH without `jj`: colocated .jj+.git repo falls back to git branch
        no_jj_path = self.iso.make_restricted_path(exclude={"jj"}, prepend_shims=False)
        res_nojj = self.runner.run_lua(
            f"""
            require("core.options")
            local spec = require("plugins.lualine")
            local jj_comp = spec.opts.sections.lualine_b[1]
            local git_comp = spec.opts.sections.lualine_b[2]
            vim.cmd.edit({str(jj_file)!r})
            return {{ jj = jj_comp.cond(), git = git_comp.cond() }}
            """,
            path=no_jj_path,
        )
        self.assertFalse(res_nojj.data["jj"])
        self.assertTrue(res_nojj.data["git"])

    @unittest.skipUnless(shutil.which("jj"), "jj not installed")
    def test_lualine_jj_real_repo_change_id_and_bookmarks(self) -> None:
        repo = make_jj_repo(self.iso.root / "jj_ll", self.iso, colocate=True)
        env = self.iso.base_env()
        f = repo / "hello.lua"
        f.write_text("return 1\n", encoding="utf-8")
        subprocess.run(["jj", "describe", "-m", "init"], cwd=str(repo), env=env, check=True, capture_output=True)
        expected_cid = subprocess.check_output(
            ["jj", "log", "--no-graph", "-r", "@", "-T", "change_id.short(8)"],
            cwd=str(repo),
            env=env,
            text=True,
        ).strip()

        res = self.runner.run_lua(
            f"""
            require("core.options")
            local spec = require("plugins.lualine")
            spec.init()
            local jj_comp = spec.opts.sections.lualine_b[1]
            local git_comp = spec.opts.sections.lualine_b[2]

            vim.cmd.edit({str(f)!r})
            local buf = vim.api.nvim_get_current_buf()
            local in_jj_colocated = jj_comp.cond()
            local in_git_colocated = git_comp.cond()
            local ok_cid = _T.wait(function() return jj_comp[1]() ~= "" end, 2000)
            local lbl_cid = jj_comp[1]()

            local r1 = vim.system({{ "jj", "bookmark", "set", "b1", "-r", "@" }}, {{ cwd = {str(repo)!r} }}):wait()
            assert(r1.code == 0, r1.stderr)
            local r2 = vim.system({{ "jj", "bookmark", "set", "b2", "-r", "@" }}, {{ cwd = {str(repo)!r} }}):wait()
            assert(r2.code == 0, r2.stderr)

            vim.api.nvim_exec_autocmds("BufWritePost", {{ buffer = buf }})
            local ok_bm = _T.wait(function() return jj_comp[1]() == "b1 b2" end, 2000)
            local lbl_bm = jj_comp[1]()

            return {{
              in_jj_colocated = in_jj_colocated,
              in_git_colocated = in_git_colocated,
              ok_cid = ok_cid,
              lbl_cid = lbl_cid,
              ok_bm = ok_bm,
              lbl_bm = lbl_bm,
              theme = spec.opts.options.theme,
              globalstatus = spec.opts.options.globalstatus,
            }}
            """
        )
        d = res.data
        self.assertTrue(d["in_jj_colocated"])
        self.assertFalse(d["in_git_colocated"])
        self.assertTrue(d["ok_cid"])
        self.assertEqual(d["lbl_cid"], expected_cid)
        self.assertTrue(d["ok_bm"])
        self.assertEqual(d["lbl_bm"], "b1 b2")
        self.assertEqual(d["theme"], "solarized")
        self.assertTrue(d["globalstatus"])

    def test_nvim_tree_dir_open_guarded_dir_up_and_leader_e(self) -> None:
        sub = self.iso.root / "proj" / "sub"
        sub.mkdir(parents=True)
        sample = sub / "f.lua"
        sample.write_text("", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            vim.opt.rtp:prepend({str(self.iso.data / "nvim" / "lazy" / "lazy.nvim")!r})
            local msgs = _T.capture_notify()
            local opened_dirs = {{}}
            local toggle_calls = {{}}
            local default_attach_bufs = {{}}
            local up_calls = 0
            local fake_root = {str(sub)!r}

            package.loaded["nvim-tree.actions.tree.open"] = {{
              open_on_directory = function(p) table.insert(opened_dirs, p) end,
            }}
            package.loaded["nvim-tree.api"] = {{
              config = {{
                mappings = {{
                  default_on_attach = function(b) table.insert(default_attach_bufs, b) end,
                }},
              }},
              tree = {{
                get_nodes = function() return {{ absolute_path = fake_root }} end,
                change_root_to_parent = function() up_calls = up_calls + 1 end,
                toggle = function(o) table.insert(toggle_calls, o) end,
              }},
              node = {{ navigate = {{}} }},
            }}
            require("core.options")
            local spec = require("plugins.nvim-tree")
            spec.init()

            -- 1. Netrw disabled
            local netrw_off = (vim.g.loaded_netrw == 1 and vim.g.loaded_netrwPlugin == 1)

            -- 2. BufEnter guards: unnamed buffer and non-directory file must NOT trigger lazy.load
            vim.cmd.enew()
            local loads_after_unnamed = #require("lazy")._calls.load
            vim.cmd.edit({str(sample)!r})
            local loads_after_file = #require("lazy")._calls.load
            local grp_still_present = pcall(vim.api.nvim_get_autocmds, {{ group = "plugins.nvim_tree.dir" }})

            -- 3. Opening a directory fires one-shot lazy.load + open_on_directory
            vim.cmd.edit({str(sub)!r})
            local lazy_load_calls = require("lazy")._calls.load
            local grp_gone = not pcall(vim.api.nvim_get_autocmds, {{ group = "plugins.nvim_tree.dir" }})

            -- 4. guarded_dir_up bound to `-` via opts.on_attach
            local orig_cwd = vim.fn.getcwd
            local orig_scandir = vim.uv.fs_scandir
            local orig_scandir_next = vim.uv.fs_scandir_next
            vim.fn.getcwd = function() return fake_root end
            local buf = vim.api.nvim_create_buf(false, true)
            spec.opts.on_attach(buf)
            local dash_map
            for _, m in ipairs(vim.api.nvim_buf_get_keymap(buf, "n")) do
              if m.lhs == "-" then dash_map = m end
            end
            assert(dash_map and dash_map.callback)
            local dash_cb = dash_map.callback

            -- Normal parent (<2000 entries) -> allowed
            dash_cb()
            local up_normal = up_calls

            -- Filesystem root -> refused with WARN
            fake_root = "/"
            dash_cb()
            local up_root = up_calls

            -- too_many_entries: fs_scandir == nil -> allowed
            fake_root = {str(sub)!r}
            vim.uv.fs_scandir = function() return nil end
            dash_cb()
            local up_nil_scandir = up_calls

            -- too_many_entries: exact 2000 entries -> allowed
            local n2000 = 0
            vim.uv.fs_scandir = function() n2000 = 0; return {{}} end
            vim.uv.fs_scandir_next = function()
              n2000 = n2000 + 1
              if n2000 <= 2000 then return "e" .. n2000, "file" end
              return nil
            end
            dash_cb()
            local up_exact_2000 = up_calls

            -- too_many_entries: 2001+ entries -> refused with WARN & stops after exactly 2001 calls
            local n_many = 0
            vim.uv.fs_scandir = function() n_many = 0; return {{}} end
            vim.uv.fs_scandir_next = function()
              n_many = n_many + 1
              if n_many <= 2005 then return "e" .. n_many, "file" end
              return nil
            end
            dash_cb()
            local up_many = up_calls
            local scandir_next_calls_on_many = n_many

            vim.uv.fs_scandir = orig_scandir
            vim.uv.fs_scandir_next = orig_scandir_next
            vim.fn.getcwd = orig_cwd

            -- 5. <leader>e on real file vs named nofile buffer
            vim.cmd.edit({str(sample)!r})
            local sample_buf = vim.api.nvim_get_current_buf()
            spec.keys[1][2]()
            vim.api.nvim_buf_delete(sample_buf, {{ force = true }})

            local nf = vim.api.nvim_create_buf(false, true)
            vim.bo[nf].buftype = "nofile"
            vim.api.nvim_buf_set_name(nf, {str(sample)!r})
            vim.api.nvim_set_current_buf(nf)
            local cwd_now = vim.fn.getcwd()
            spec.keys[1][2]()

            return {{
              netrw_off = netrw_off,
              loads_after_unnamed = loads_after_unnamed,
              loads_after_file = loads_after_file,
              grp_still_present = grp_still_present,
              lazy_load_calls = lazy_load_calls,
              opened_dirs = opened_dirs,
              grp_gone = grp_gone,
              default_attach_matched = (#default_attach_bufs == 1 and default_attach_bufs[1] == buf),
              dash_nowait = dash_map.nowait,
              up_normal = up_normal,
              up_root = up_root,
              up_nil_scandir = up_nil_scandir,
              up_exact_2000 = up_exact_2000,
              up_many = up_many,
              scandir_next_calls_on_many = scandir_next_calls_on_many,
              toggle_calls = toggle_calls,
              cwd_now = cwd_now,
              cmd = spec.cmd,
              filters_dotfiles = spec.opts.filters.dotfiles,
              sync_root_with_cwd = spec.opts.sync_root_with_cwd,
              respect_buf_cwd = spec.opts.respect_buf_cwd,
              git_enabled = spec.opts.git.enable,
              watchers_enabled = spec.opts.filesystem_watchers.enable,
              msgs = msgs,
            }}
            """,
            load_init=False,
        )
        d = res.data
        self.assertTrue(d["netrw_off"])
        self.assertEqual(d["loads_after_unnamed"], 0)
        self.assertEqual(d["loads_after_file"], 0)
        self.assertTrue(d["grp_still_present"])
        self.assertEqual(d["lazy_load_calls"], [{"plugins": ["nvim-tree.lua"]}])
        self.assertEqual(d["opened_dirs"], [str(sub)])
        self.assertTrue(d["grp_gone"])
        self.assertTrue(d["default_attach_matched"])
        self.assertEqual(d["dash_nowait"], 1)
        self.assertEqual(d["up_normal"], 1)
        self.assertEqual(d["up_root"], 1)
        self.assertEqual(d["up_nil_scandir"], 2)
        self.assertEqual(d["up_exact_2000"], 3)
        self.assertEqual(d["up_many"], 3)
        self.assertEqual(d["scandir_next_calls_on_many"], 2001)
        self.assertNotEqual(d["cwd_now"], str(sub))
        self.assertEqual(d["toggle_calls"][0], {"path": str(sub), "find_file": True, "focus": True})
        self.assertEqual(d["toggle_calls"][1], {"path": d["cwd_now"], "find_file": True, "focus": True})
        self.assertEqual(d["cmd"], ["NvimTreeToggle", "NvimTreeOpen", "NvimTreeFindFile"])
        self.assertFalse(d["filters_dotfiles"])
        self.assertFalse(d["sync_root_with_cwd"])
        self.assertFalse(d["respect_buf_cwd"])
        self.assertFalse(d["git_enabled"])
        self.assertFalse(d["watchers_enabled"])
        self.assertTrue(any("filesystem root" in m["msg"] for m in d["msgs"]))
        self.assertTrue(any("more than 2000 entries" in m["msg"] for m in d["msgs"]))

    def test_nvim_tmux_navigation_headless_leak_fix_and_ui_lifecycle(self) -> None:
        # 1. spec.keys invocation + flag_pane() early-return guards (NVIM set, TMUX unset, TMUX without TMUX_PANE)
        res_guards = self.runner.run_lua(
            """
            local nav_calls = {}
            package.loaded["nvim-tmux-navigation"] = {
              NvimTmuxNavigateLeft = function() table.insert(nav_calls, "NvimTmuxNavigateLeft") end,
              NvimTmuxNavigateDown = function() table.insert(nav_calls, "NvimTmuxNavigateDown") end,
              NvimTmuxNavigateUp = function() table.insert(nav_calls, "NvimTmuxNavigateUp") end,
              NvimTmuxNavigateRight = function() table.insert(nav_calls, "NvimTmuxNavigateRight") end,
            }
            local spec = require("plugins.nvim-tmux-navigation")
            local key_lhs = {}
            for _, k in ipairs(spec.keys) do
              table.insert(key_lhs, k[1])
              k[2]()
            end

            local function has_group()
              return pcall(vim.api.nvim_get_autocmds, { group = "tmux_is_vim" })
            end

            -- NVIM set -> early return, no augroup
            vim.env.TMUX = "/tmp/fake,1,0"
            vim.env.TMUX_PANE = "%7"
            vim.env.NVIM = "/tmp/outer.sock"
            spec.init()
            local grp_with_nvim = has_group()

            -- TMUX unset -> early return, no augroup
            vim.env.NVIM = nil
            vim.env.TMUX = nil
            vim.env.TMUX_PANE = "%7"
            spec.init()
            local grp_without_tmux = has_group()

            -- TMUX set without TMUX_PANE -> early return, no augroup
            vim.env.TMUX = "/tmp/fake,1,0"
            vim.env.TMUX_PANE = nil
            spec.init()
            local grp_without_pane = has_group()

            return {
              key_lhs = key_lhs,
              nav_calls = nav_calls,
              grp_with_nvim = grp_with_nvim,
              grp_without_tmux = grp_without_tmux,
              grp_without_pane = grp_without_pane,
            }
            """
        )
        g = res_guards.data
        self.assertEqual(g["key_lhs"], ["<C-h>", "<C-j>", "<C-k>", "<C-l>"])
        self.assertEqual(
            g["nav_calls"],
            [
                "NvimTmuxNavigateLeft",
                "NvimTmuxNavigateDown",
                "NvimTmuxNavigateUp",
                "NvimTmuxNavigateRight",
            ],
        )
        self.assertFalse(g["grp_with_nvim"])
        self.assertFalse(g["grp_without_tmux"])
        self.assertFalse(g["grp_without_pane"])

        # 2. Regression check: in headless inside tmux, VimEnter does NOT arm VimLeavePre/VimResume
        res_hl = self.runner.run_lua(
            """
            local calls = {}
            vim.system = function(cmd, opts)
              table.insert(calls, cmd)
              return { wait = function() end }
            end
            vim.fn.executable = function() return 1 end
            local spec = require("plugins.nvim-tmux-navigation")
            spec.init()
            vim.api.nvim_exec_autocmds("VimEnter", {})
            local aucmds = vim.api.nvim_get_autocmds({ group = "tmux_is_vim" })
            vim.api.nvim_exec_autocmds("VimLeavePre", {})
            return { calls = calls, events = vim.tbl_map(function(a) return a.event end, aucmds) }
            """,
            extra_env={"TMUX": "/tmp/fake,1,0", "TMUX_PANE": "%7"},
        )
        self.assertEqual(res_hl.data["calls"], [])
        self.assertEqual(res_hl.data["events"], ["VimEnter"])

        # 3. UI-attached lifecycle: VimEnter -> on() + watcher, VimSuspend -> off(), VimResume -> on(), VimLeavePre -> off()
        res_ui = self.runner.run_lua(
            """
            local calls = {}
            local waits = 0
            vim.api.nvim_list_uis = function() return { {} } end
            vim.fn.executable = function() return 1 end
            vim.system = function(cmd, opts)
              table.insert(calls, {
                cmd = cmd,
                opts = opts,
              })
              return { wait = function() waits = waits + 1 end }
            end
            local spec = require("plugins.nvim-tmux-navigation")
            spec.init()
            vim.api.nvim_exec_autocmds("VimEnter", {})
            vim.api.nvim_exec_autocmds("VimSuspend", {})
            vim.api.nvim_exec_autocmds("VimResume", {})
            vim.api.nvim_exec_autocmds("VimLeavePre", {})
            return {
              pid = tostring(vim.fn.getpid()),
              calls = calls,
              waits = waits,
              zoomed = spec.opts.disable_when_zoomed,
            }
            """,
            extra_env={"TMUX": "/tmp/fake,1,0", "TMUX_PANE": "%7"},
        )
        d = res_ui.data
        pid = d["pid"]
        expected_set = ["tmux", "set", "-p", "-t", "%7", "@is_vim", pid]
        expected_unset_args = [
            "if",
            "-F",
            "-t",
            "%7",
            f"#{{==:#{{@is_vim}},{pid}}}",
            "set -pu -t %7 @is_vim",
        ]
        expected_off = ["tmux", *expected_unset_args]
        expected_watcher = ["sh", "-c", 'read _; exec tmux "$@"', "sh", *expected_unset_args]

        self.assertEqual(len(d["calls"]), 5)  # on, watcher, suspend off, resume on, leave off
        self.assertEqual(d["calls"][0]["cmd"], expected_set)
        self.assertEqual(d["calls"][1]["cmd"], expected_watcher)
        self.assertEqual(
            d["calls"][1]["opts"],
            {"stdin": True, "stdout": False, "stderr": False, "detach": True},
        )
        self.assertEqual(d["calls"][2]["cmd"], expected_off)
        self.assertEqual(d["calls"][3]["cmd"], expected_set)
        self.assertEqual(d["calls"][4]["cmd"], expected_off)
        self.assertEqual(d["waits"], 2)
        self.assertTrue(d["zoomed"])

        # 4. Missing tmux binary does not crash even with UI attached
        res_notmux = self.runner.run_lua(
            """
            local calls = {}
            vim.api.nvim_list_uis = function() return { {} } end
            vim.fn.executable = function() return 0 end
            vim.system = function(cmd) table.insert(calls, cmd) end
            local spec = require("plugins.nvim-tmux-navigation")
            spec.init()
            vim.api.nvim_exec_autocmds("VimEnter", {})
            vim.api.nvim_exec_autocmds("VimLeavePre", {})
            return { calls = calls }
            """,
            extra_env={"TMUX": "/tmp/fake,1,0", "TMUX_PANE": "%7"},
        )
        self.assertEqual(res_notmux.data["calls"], [])

    def test_snacks_bufferline_dropbar_neominimap_and_solarized(self) -> None:
        real_tmux_dir = self.iso.root / "dotfiles_tmux"
        real_tmux_dir.mkdir(parents=True)
        xdg_custom = self.iso.root / "xdg_custom"
        xdg_custom.mkdir(parents=True)
        (xdg_custom / "tmux").symlink_to(real_tmux_dir)

        res = self.runner.run_lua(
            f"""
            local msgs = _T.capture_notify()
            require("core.options")

            -- snacks.lua
            local find_calls = {{}}
            local grep_calls = {{}}
            local recent_calls = 0
            local lsp_sym_calls = 0
            local restored_calls = 0
            package.loaded["telescope.builtin"] = {{
              find_files = function(o) table.insert(find_calls, o == nil and "NIL" or o) end,
              live_grep = function(o) table.insert(grep_calls, o == nil and "NIL" or o) end,
            }}
            package.loaded["telescope"] = {{
              extensions = {{ recent_files = {{ pick = function() recent_calls = recent_calls + 1 end }} }},
            }}
            _G.Snacks = {{
              picker = {{ lsp_symbols = function() lsp_sym_calls = lsp_sym_calls + 1 end }},
            }}
            local snacks = require("plugins.snacks")
            package.loaded.lazy = nil
            local sopts = snacks.opts()
            local keys = {{}}
            for _, k in ipairs(sopts.dashboard.preset.keys) do keys[k.key] = k end
            local lazy_enabled_nil = keys["L"].enabled

            package.loaded.lazy = {{}}
            local sopts_with_lazy = snacks.opts()
            local lazy_enabled_loaded = nil
            for _, k in ipairs(sopts_with_lazy.dashboard.preset.keys) do
              if k.key == "L" then lazy_enabled_loaded = k.enabled end
            end
            package.loaded.lazy = nil

            local orig_xdg = vim.env.XDG_CONFIG_HOME
            local stdpath_config = vim.fn.stdpath("config")
            keys["f"].action()
            keys["g"].action()
            keys["c"].action()
            keys["r"].action()
            vim.env.XDG_CONFIG_HOME = ""
            keys["t"].action() -- empty XDG_CONFIG_HOME fallback to ~/.config/tmux
            vim.env.XDG_CONFIG_HOME = {str(xdg_custom)!r}
            keys["t"].action() -- non-empty XDG_CONFIG_HOME with symlink -> vim.fn.resolve() target
            vim.env.XDG_CONFIG_HOME = orig_xdg
            keys["s"].action() -- warns when _G.restore_current_workspace_session nil
            _G.restore_current_workspace_session = function() restored_calls = restored_calls + 1 end
            keys["s"].action() -- happy path
            snacks.keys[1][2]()

            -- bufferline.lua (with linked Normal & CursorLine groups to verify link = false)
            local bl = require("plugins.bufferline")
            vim.api.nvim_set_hl(0, "TestNormalBase", {{ fg = 0x112233, bg = 0x445566 }})
            vim.api.nvim_set_hl(0, "TestCursorLineBase", {{ bg = 0x778899 }})
            vim.api.nvim_set_hl(0, "Normal", {{ link = "TestNormalBase" }})
            vim.api.nvim_set_hl(0, "CursorLine", {{ link = "TestCursorLineBase" }})
            local defaults = {{
              highlights = {{
                fill = {{}},
                background = {{}},
                buffer_selected = {{}},
                close_button_selected = {{}},
                separator = {{}},
                separator_selected = {{}},
              }},
            }}
            local hls = bl.opts.highlights(defaults)
            local fmt_short = bl.opts.options.name_formatter({{ name = "a.lua" }})
            local fmt_long = bl.opts.options.name_formatter({{ name = "very_long_filename_12345.lua" }})

            -- neominimap.lua
            local nm = require("plugins.neominimap")
            nm.init()
            local buf = vim.api.nvim_get_current_buf()
            local nm_normal = vim.g.neominimap.buf_filter(buf)
            vim.b[buf].bigfile = true
            local nm_big = vim.g.neominimap.buf_filter(buf)
            vim.b[buf].bigfile = false

            -- dropbar.lua & solarized.lua
            local db = require("plugins.dropbar")
            local sol = require("plugins.solarized")
            local sol_order = {{}}
            local sol_setup_opts = nil
            package.loaded["solarized"] = {{
              setup = function(o)
                sol_setup_opts = o
                table.insert(sol_order, "setup")
              end,
            }}
            local orig_cs = vim.cmd.colorscheme
            vim.cmd.colorscheme = function(name) table.insert(sol_order, "cs:" .. name) end
            sol.config(nil, {{ variant = "autumn" }})
            vim.cmd.colorscheme = orig_cs

            return {{
              snacks_lazy = snacks.lazy,
              snacks_bigfile_enabled = sopts.bigfile.enabled,
              snacks_bigfile_notify = sopts.bigfile.notify,
              snacks_bigsize = sopts.bigfile.size,
              snacks_bigfile_line_length_huge = (sopts.bigfile.line_length == math.huge),
              core_bigsize = require("core.options").bigfile_size,
              snacks_input_enabled = sopts.input.enabled,
              snacks_notifier_enabled = sopts.notifier.enabled,
              snacks_picker_enabled = sopts.picker.enabled,
              snacks_key_n = keys["n"].action,
              snacks_key_q = keys["q"].action,
              snacks_key_L_action = keys["L"].action,
              lazy_enabled_nil = lazy_enabled_nil,
              lazy_enabled_loaded = lazy_enabled_loaded,
              snacks_lsp_key = snacks.keys[1][1],
              lsp_sym_calls = lsp_sym_calls,
              find_calls = find_calls,
              grep_calls = grep_calls,
              stdpath_config = stdpath_config,
              recent_calls = recent_calls,
              restored_calls = restored_calls,
              bl_event = bl.event,
              bl_diagnostics = bl.opts.options.diagnostics,
              bl_show_close_icon = bl.opts.options.show_close_icon,
              bl_offsets = bl.opts.options.offsets,
              bl_hls = hls,
              bl_orig_unmutated = (defaults.highlights.fill.bg == nil),
              fmt_short = fmt_short,
              fmt_long = fmt_long,
              nm_auto = vim.g.neominimap.auto_enable,
              nm_layout = vim.g.neominimap.layout,
              nm_cmd = nm.cmd,
              nm_keys = vim.tbl_map(function(k) return {{ k[1], k[2] }} end, nm.keys),
              nm_normal = nm_normal,
              nm_big = nm_big,
              db_events = db.event,
              db_depth = db.opts.sources.path.max_depth,
              sol_lazy = sol.lazy,
              sol_prio = sol.priority,
              snacks_prio = snacks.priority,
              sol_order = sol_order,
              sol_setup_opts = sol_setup_opts,
              msgs = msgs,
            }}
            """
        )
        d = res.data
        # snacks.lua
        self.assertFalse(d["snacks_lazy"])
        self.assertTrue(d["snacks_bigfile_enabled"])
        self.assertFalse(d["snacks_bigfile_notify"])
        self.assertEqual(d["snacks_bigsize"], d["core_bigsize"])
        self.assertTrue(d["snacks_bigfile_line_length_huge"])
        self.assertTrue(d["snacks_input_enabled"])
        self.assertTrue(d["snacks_notifier_enabled"])
        self.assertTrue(d["snacks_picker_enabled"])
        self.assertEqual(d["snacks_key_n"], ":ene | startinsert")
        self.assertEqual(d["snacks_key_q"], ":qa")
        self.assertEqual(d["snacks_key_L_action"], ":Lazy")
        self.assertFalse(d["lazy_enabled_nil"])
        self.assertTrue(d["lazy_enabled_loaded"])
        self.assertEqual(d["snacks_lsp_key"], "<leader>ss")
        self.assertEqual(d["lsp_sym_calls"], 1)
        self.assertEqual(d["grep_calls"], ["NIL"])
        self.assertEqual(len(d["find_calls"]), 4)
        self.assertEqual(d["find_calls"][0], "NIL")
        self.assertEqual(d["find_calls"][1], {"cwd": d["stdpath_config"], "follow": True})
        self.assertTrue(d["find_calls"][2]["cwd"].endswith("/.config/tmux"), d["find_calls"][2])
        self.assertTrue(d["find_calls"][2]["hidden"])
        self.assertTrue(d["find_calls"][2]["follow"])
        self.assertEqual(d["find_calls"][2]["prompt_title"], "tmux config")
        self.assertEqual(
            d["find_calls"][3],
            {
                "cwd": str(real_tmux_dir),
                "hidden": True,
                "follow": True,
                "prompt_title": "tmux config",
            },
        )
        self.assertEqual(d["recent_calls"], 1)
        self.assertEqual(d["restored_calls"], 1)
        self.assertTrue(any("No session support loaded" in m["msg"] for m in d["msgs"]))

        # bufferline.lua
        self.assertEqual(d["bl_event"], "VeryLazy")
        self.assertEqual(d["bl_diagnostics"], "nvim_lsp")
        self.assertFalse(d["bl_show_close_icon"])
        self.assertEqual(
            d["bl_offsets"],
            [{"filetype": "NvimTree", "text": "File Explorer", "text_align": "left", "separator": True}],
        )
        hls = d["bl_hls"]
        self.assertEqual(hls["fill"]["bg"], 0x445566)
        self.assertEqual(hls["background"]["bg"], 0x778899)
        self.assertEqual(
            hls["buffer_selected"],
            {"bg": 0x445566, "fg": 0x112233, "bold": True, "italic": False},
        )
        self.assertEqual(hls["close_button_selected"]["bg"], 0x445566)
        self.assertEqual(hls["separator"], {"bg": 0x778899, "fg": 0x445566})
        self.assertEqual(hls["separator_selected"], {"bg": 0x445566, "fg": 0x445566})
        self.assertTrue(d["bl_orig_unmutated"])
        self.assertEqual(d["fmt_short"], "a.lua" + " " * 15)
        self.assertEqual(d["fmt_long"], "very_long_filename_12345.lua")

        # neominimap.lua
        self.assertFalse(d["nm_auto"])
        self.assertEqual(d["nm_layout"], "float")
        self.assertEqual(d["nm_cmd"], "Neominimap")
        self.assertEqual(
            d["nm_keys"],
            [
                ["<leader>mt", "<cmd>Neominimap Toggle<cr>"],
                ["<leader>mf", "<cmd>Neominimap ToggleFocus<cr>"],
            ],
        )
        self.assertTrue(d["nm_normal"])
        self.assertFalse(d["nm_big"])

        # dropbar.lua & solarized.lua
        self.assertEqual(d["db_events"], ["BufReadPost", "BufNewFile"])
        self.assertEqual(d["db_depth"], 1)
        self.assertFalse(d["sol_lazy"])
        self.assertGreater(d["sol_prio"], d["snacks_prio"])
        self.assertEqual(d["sol_order"], ["setup", "cs:solarized"])
        self.assertEqual(d["sol_setup_opts"], {"variant": "autumn"})


if __name__ == "__main__":
    unittest.main()
