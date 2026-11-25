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
            local captured = {{ diff_opts = nil, move_opts = nil, sess_opts = nil, ref_calls = {{}}, sys_cmds = {{}}, pending_cbs = {{}} }}
            local diff_data = nil
            local enabled_bufs = {{}}
            local toggled_bufs = {{}}
            local reset_calls = {{}}
            local sess_written = {{}}
            local sess_read = {{}}
            local detected = {{}}

            _G.MiniDiff = {{
              set_ref_text = function(buf, txt) table.insert(captured.ref_calls, {{ buf = buf, txt = txt }}) end,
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
              write = function(n) table.insert(sess_written, n) end,
              read = function(n) table.insert(sess_read, n) end,
            }}

            vim.fn.executable = function(bin) return bin == "jj" and 1 or 0 end
            vim.system = function(cmd, opts, cb)
              table.insert(captured.sys_cmds, cmd)
              table.insert(captured.pending_cbs, cb)
            end

            local spec = require("plugins.mini")
            spec.config()

            local jjs = captured.diff_opts.source[1]
            -- Guards: unnamed, bigfile, git-only all return false
            local unnamed_ok = jjs.attach(vim.api.nvim_get_current_buf())
            vim.cmd.edit(vim.fn.fnameescape({str(g_file)!r}))
            local git_ok = jjs.attach(vim.api.nvim_get_current_buf())
            vim.cmd.edit(vim.fn.fnameescape({str(tricky_file)!r}))
            local jbuf = vim.api.nvim_get_current_buf()
            vim.b[jbuf].bigfile = true
            local big_ok = jjs.attach(jbuf)
            vim.b[jbuf].bigfile = false

            -- Valid jj file: verify \\ and " escaping in root-file:"..."
            jjs.attach(jbuf)
            local first_cmd = captured.sys_cmds[1]

            -- Regression check: detach BEFORE async callback fires -> set_ref_text MUST NOT be called!
            jjs.detach(jbuf)
            captured.pending_cbs[1]({{ code = 0, stdout = "late" }})
            vim.wait(30)
            local ref_after_detach = #captured.ref_calls

            -- Re-attach, fire callback while attached -> set_ref_text receives stdout
            jjs.attach(jbuf)
            captured.pending_cbs[2]({{ code = 0, stdout = "parent_text" }})
            vim.wait(30)
            local ref_while_attached = captured.ref_calls[1]
            jjs.detach(jbuf)

            -- plain_signs links MiniDiffSignAdd -> SignColumn and re-links on ColorScheme
            local hl_add = vim.api.nvim_get_hl(0, {{ name = "MiniDiffSignAdd" }}).link

            -- <leader>vo / <leader>vu keymaps
            local function km(lhs)
              for _, m in ipairs(vim.api.nvim_get_keymap("n")) do
                if m.lhs == lhs then return m.callback end
              end
            end
            km(" vo")()
            diff_data = {{}}
            km(" vo")()
            km(" vu")()

            -- Sessions: headless VimLeavePre does NOT write; UI VimLeavePre writes escaped cwd name
            vim.api.nvim_exec_autocmds("VimLeavePre", {{}})
            local written_headless = #sess_written
            vim.api.nvim_list_uis = function() return {{ {{}} }} end
            vim.api.nvim_exec_autocmds("VimLeavePre", {{}})
            local written_ui = #sess_written

            -- _G.restore_current_workspace_session: warn if absent, read if present
            _G.restore_current_workspace_session()
            local expected_name = vim.fn.getcwd():gsub("[/\\\\:]", "%%")
            detected[expected_name] = true
            _G.restore_current_workspace_session()

            return {{
              unnamed_ok = unnamed_ok,
              git_ok = git_ok,
              big_ok = big_ok,
              first_cmd = first_cmd,
              ref_after_detach = ref_after_detach,
              ref_while_attached = ref_while_attached,
              hl_add = hl_add,
              enabled_count = #enabled_bufs,
              toggled_count = #toggled_bufs,
              reset_count = #reset_calls,
              move_left = captured.move_opts.mappings.left,
              written_headless = written_headless,
              written_ui = written_ui,
              sess_read = sess_read,
              expected_name = expected_name,
              msgs = msgs,
            }}
            """
        )
        d = res.data
        self.assertFalse(d["unnamed_ok"])
        self.assertFalse(d["git_ok"])
        self.assertFalse(d["big_ok"])
        self.assertEqual(d["first_cmd"][-1], 'root-file:"sub\\\\dir/a\\"b.txt"')
        self.assertEqual(d["ref_after_detach"], 0)
        self.assertEqual(d["ref_while_attached"]["txt"], "parent_text")
        self.assertEqual(d["hl_add"], "SignColumn")
        self.assertEqual(d["enabled_count"], 1)
        self.assertEqual(d["toggled_count"], 2)
        self.assertEqual(d["reset_count"], 1)
        self.assertEqual(d["move_left"], "")
        self.assertEqual(d["written_headless"], 0)
        self.assertEqual(d["written_ui"], 1)
        self.assertEqual(d["sess_read"], [d["expected_name"]])
        self.assertTrue(any("No session found for workspace" in m["msg"] for m in d["msgs"]))

    @unittest.skipUnless(shutil.which("jj"), "jj not installed")
    def test_lualine_jj_real_repo_ttl_cache_colocated_and_missing_jj(self) -> None:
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

        # 1. Real jj repo: populates 8-char change_id, then bookmark after force refresh
        res = self.runner.run_lua(
            f"""
            require("core.options")
            local spec = require("plugins.lualine")
            spec.init()
            local jj_comp = spec.opts.sections.lualine_b[1]
            local git_comp = spec.opts.sections.lualine_b[2]
            local diff_comp = spec.opts.sections.lualine_b[3]
            local path_comp = spec.opts.sections.lualine_c[1]

            vim.cmd.edit({str(f)!r})
            local in_jj_colocated = jj_comp.cond()
            local in_git_colocated = git_comp.cond()
            local ok = _T.wait(function() return jj_comp[1]() ~= "" end, 2000)
            local lbl_cid = jj_comp[1]()

            -- diff_source mapping
            local diff_nil = diff_comp.source()
            vim.b.minidiff_summary = {{ add = 2, change = 3, delete = 4 }}
            local diff_mapped = diff_comp.source()
            local path_str = path_comp[1]()

            -- Bigfile hides jj_root
            vim.b.bigfile = true
            local in_jj_big = jj_comp.cond()
            vim.b.bigfile = false

            return {{
              in_jj_colocated = in_jj_colocated,
              in_git_colocated = in_git_colocated,
              ok = ok,
              lbl_cid = lbl_cid,
              diff_nil = diff_nil,
              diff_mapped = diff_mapped,
              path_str = path_str,
              in_jj_big = in_jj_big,
            }}
            """
        )
        d = res.data
        self.assertTrue(d["in_jj_colocated"])
        self.assertFalse(d["in_git_colocated"])
        self.assertTrue(d["ok"])
        self.assertEqual(d["lbl_cid"], expected_cid)
        self.assertIsNone(d.get("diff_nil"))
        self.assertEqual(d["diff_mapped"], {"added": 2, "modified": 3, "removed": 4})
        self.assertTrue(d["path_str"].endswith("hello.lua"))
        self.assertFalse(d["in_jj_big"])

        # 2. Regression check: colocated repo when `jj` is NOT executable -> git branch stays visible!
        no_jj_path = self.iso.make_restricted_path(exclude={"jj"}, prepend_shims=False)
        res_nojj = self.runner.run_lua(
            f"""
            require("core.options")
            local spec = require("plugins.lualine")
            local jj_comp = spec.opts.sections.lualine_b[1]
            local git_comp = spec.opts.sections.lualine_b[2]
            vim.cmd.edit({str(f)!r})
            return {{ jj = jj_comp.cond(), git = git_comp.cond() }}
            """,
            path=no_jj_path,
        )
        self.assertFalse(res_nojj.data["jj"])
        self.assertTrue(res_nojj.data["git"])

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
            local up_calls = 0
            local fake_root = {str(sub)!r}

            package.loaded["nvim-tree.actions.tree.open"] = {{
              open_on_directory = function(p) table.insert(opened_dirs, p) end,
            }}
            package.loaded["nvim-tree.api"] = {{
              config = {{ mappings = {{ default_on_attach = function() end }} }},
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

            -- 2. Opening a directory fires one-shot lazy.load + open_on_directory
            vim.cmd.edit({str(sub)!r})
            local lazy_loads = #require("lazy")._calls.load
            local grp_gone = not pcall(vim.api.nvim_get_autocmds, {{ group = "plugins.nvim_tree.dir" }})

            -- 3. guarded_dir_up bound to `-` via opts.on_attach
            local orig_cwd = vim.fn.getcwd
            vim.fn.getcwd = function() return fake_root end
            local buf = vim.api.nvim_create_buf(false, true)
            spec.opts.on_attach(buf)
            local dash_cb
            for _, m in ipairs(vim.api.nvim_buf_get_keymap(buf, "n")) do
              if m.lhs == "-" then dash_cb = m.callback end
            end
            assert(dash_cb)

            -- Normal parent (<2000 entries) -> allowed
            dash_cb()
            local up_normal = up_calls

            -- Filesystem root -> refused with WARN
            fake_root = "/"
            dash_cb()
            local up_root = up_calls

            -- >2000 entries (stub fs_scandir) -> refused with WARN
            fake_root = {str(sub)!r}
            local n = 0
            vim.uv.fs_scandir = function() n = 0; return {{}} end
            vim.uv.fs_scandir_next = function()
              n = n + 1
              if n <= 2005 then return "e" .. n, "file" end
              return nil
            end
            dash_cb()
            local up_many = up_calls
            vim.fn.getcwd = orig_cwd

            -- 4. <leader>e on real file vs nofile
            vim.cmd.edit({str(sample)!r})
            spec.keys[1][2]()
            local nf = vim.api.nvim_create_buf(false, true)
            vim.bo[nf].buftype = "nofile"
            vim.api.nvim_set_current_buf(nf)
            spec.keys[1][2]()

            return {{
              netrw_off = netrw_off,
              lazy_loads = lazy_loads,
              opened_dirs = opened_dirs,
              grp_gone = grp_gone,
              up_normal = up_normal,
              up_root = up_root,
              up_many = up_many,
              toggle_calls = toggle_calls,
              git_enabled = spec.opts.git.enable,
              watchers_enabled = spec.opts.filesystem_watchers.enable,
              msgs = msgs,
            }}
            """,
            load_init=False,
        )
        d = res.data
        self.assertTrue(d["netrw_off"])
        self.assertEqual(d["lazy_loads"], 1)
        self.assertEqual(d["opened_dirs"], [str(sub)])
        self.assertTrue(d["grp_gone"])
        self.assertEqual(d["up_normal"], 1)
        self.assertEqual(d["up_root"], 1)
        self.assertEqual(d["up_many"], 1)
        self.assertEqual(d["toggle_calls"][0]["path"], str(sub))
        self.assertNotEqual(d["toggle_calls"][1]["path"], str(sample))
        self.assertFalse(d["git_enabled"])
        self.assertFalse(d["watchers_enabled"])
        self.assertTrue(any("filesystem root" in m["msg"] for m in d["msgs"]))
        self.assertTrue(any("more than 2000 entries" in m["msg"] for m in d["msgs"]))

    def test_nvim_tmux_navigation_headless_leak_fix_and_ui_lifecycle(self) -> None:
        # 1. Regression check: in headless inside tmux, VimEnter does NOT arm VimLeavePre/VimResume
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

        # 2. UI-attached lifecycle: VimEnter -> on() + watcher + registers VimResume/VimSuspend/VimLeavePre
        res_ui = self.runner.run_lua(
            """
            local calls = {}
            local waits = 0
            vim.api.nvim_list_uis = function() return { {} } end
            vim.fn.executable = function() return 1 end
            vim.system = function(cmd, opts)
              table.insert(calls, { cmd = cmd, detach = opts and opts.detach or false })
              return { wait = function() waits = waits + 1 end }
            end
            local spec = require("plugins.nvim-tmux-navigation")
            spec.init()
            vim.api.nvim_exec_autocmds("VimEnter", {})
            vim.api.nvim_exec_autocmds("VimResume", {})
            vim.api.nvim_exec_autocmds("VimLeavePre", {})
            return { calls = calls, waits = waits, zoomed = spec.opts.disable_when_zoomed }
            """,
            extra_env={"TMUX": "/tmp/fake,1,0", "TMUX_PANE": "%7"},
        )
        d = res_ui.data
        self.assertEqual(len(d["calls"]), 4)  # on, watcher, resume on, leave off
        self.assertEqual(d["calls"][0]["cmd"][:4], ["tmux", "set", "-p", "-t"])
        self.assertTrue(d["calls"][1]["detach"])
        self.assertEqual(d["calls"][3]["cmd"][:2], ["tmux", "if"])
        self.assertEqual(d["waits"], 1)
        self.assertTrue(d["zoomed"])

        # 3. Missing tmux binary does not crash even with UI attached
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
        res = self.runner.run_lua(
            """
            local msgs = _T.capture_notify()
            require("core.options")

            -- snacks.lua
            local find_calls = {}
            local recent_calls = 0
            package.loaded["telescope.builtin"] = {
              find_files = function(o) table.insert(find_calls, o or "NIL") end,
              live_grep = function() end,
            }
            package.loaded["telescope"] = {
              extensions = { recent_files = { pick = function() recent_calls = recent_calls + 1 end } },
            }
            local snacks = require("plugins.snacks")
            local sopts = snacks.opts()
            local keys = {}
            for _, k in ipairs(sopts.dashboard.preset.keys) do keys[k.key] = k end
            keys["r"].action()
            keys["t"].action() -- tests empty XDG_CONFIG_HOME fallback to ~/.config/tmux
            keys["s"].action() -- warns when _G.restore_current_workspace_session nil

            -- bufferline.lua
            local bl = require("plugins.bufferline")
            vim.api.nvim_set_hl(0, "Normal", { fg = 0x112233, bg = 0x445566 })
            vim.api.nvim_set_hl(0, "CursorLine", { bg = 0x778899 })
            local defaults = {
              highlights = {
                fill = {},
                background = {},
                buffer_selected = {},
                separator = {},
              },
            }
            local hls = bl.opts.highlights(defaults)
            local fmt_short = bl.opts.options.name_formatter({ name = "a.lua" })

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
            local sol_order = {}
            package.loaded["solarized"] = { setup = function() table.insert(sol_order, "setup") end }
            local orig_cs = vim.cmd.colorscheme
            vim.cmd.colorscheme = function(name) table.insert(sol_order, "cs:" .. name) end
            sol.config(nil, sol.opts)
            vim.cmd.colorscheme = orig_cs

            return {
              snacks_bigsize = sopts.bigfile.size,
              core_bigsize = require("core.options").bigfile_size,
              recent_calls = recent_calls,
              tmux_cfg_cwd = find_calls[1] and find_calls[1].cwd,
              bl_fill_bg = hls.fill.bg,
              bl_bg_bg = hls.background.bg,
              bl_sel_bold = hls.buffer_selected.bold,
              bl_sep_fg = hls.separator.fg,
              bl_orig_unmutated = (defaults.highlights.fill.bg == nil),
              fmt_short_len = #fmt_short,
              nm_auto = vim.g.neominimap.auto_enable,
              nm_normal = nm_normal,
              nm_big = nm_big,
              db_events = db.event,
              db_depth = db.opts.sources.path.max_depth,
              sol_prio = sol.priority,
              snacks_prio = snacks.priority,
              sol_order = sol_order,
              msgs = msgs,
            }
            """,
            extra_env={"XDG_CONFIG_HOME": ""},
        )
        d = res.data
        self.assertEqual(d["snacks_bigsize"], d["core_bigsize"])
        self.assertEqual(d["recent_calls"], 1)
        self.assertTrue(d["tmux_cfg_cwd"].endswith("/.config/tmux"), d["tmux_cfg_cwd"])
        self.assertEqual(d["bl_fill_bg"], 0x445566)
        self.assertEqual(d["bl_bg_bg"], 0x778899)
        self.assertTrue(d["bl_sel_bold"])
        self.assertEqual(d["bl_sep_fg"], 0x445566)
        self.assertTrue(d["bl_orig_unmutated"])
        self.assertEqual(d["fmt_short_len"], 20)
        self.assertFalse(d["nm_auto"])
        self.assertTrue(d["nm_normal"])
        self.assertFalse(d["nm_big"])
        self.assertEqual(d["db_events"], ["BufReadPost", "BufNewFile"])
        self.assertEqual(d["db_depth"], 1)
        self.assertGreater(d["sol_prio"], d["snacks_prio"])
        self.assertEqual(d["sol_order"], ["setup", "cs:solarized"])
        self.assertTrue(any("No session support loaded" in m["msg"] for m in d["msgs"]))


if __name__ == "__main__":
    unittest.main()
