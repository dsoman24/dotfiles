"""Regression tests for nvim/.config/nvim/lua/dsoman24/{layer,style,tex}.lua."""

from __future__ import annotations

import unittest

from tests.common import IsolatedEnv, make_git_repo
from tests.nvim.helpers import NvimRunner, requires_nvim


@requires_nvim((0, 11))
class TestDsoman24Layer(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_ds24_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)

    def test_layer_does_not_clobber_downstream_reload_prefixes_and_reloads(self) -> None:
        runner = NvimRunner(self.iso, config_mode="copy", seed_fake_lazy=True)
        zzz = runner.config_dir / "lua" / "zzz_work"
        zzz.mkdir(parents=True)
        (zzz / "layer.lua").write_text(
            'return { setup = function() require("core.registry").provide("reload_prefixes", { "^work_helper%." }) end }\n',
            encoding="utf-8",
        )
        res = runner.run_lua(
            """
            local msgs = _T.capture_notify()
            local reg = require("core.registry")
            package.loaded["dsoman24.style"] = { setup = function() end, servers = {}, _sentinel = true }
            package.loaded["dsoman24.tex"] = { setup = function() end, texlab = {} }
            package.loaded["work_helper.x"] = { ok = true }

            require("core.options")
            require("core.keymaps")
            require("core.layers").load()

            -- Simulate <leader>rc reload_config()
            local reload_cb
            for _, m in ipairs(vim.api.nvim_get_keymap("n")) do
              if m.lhs == " rc" then
                reload_cb = m.callback
                break
              end
            end
            assert(reload_cb, "missing <leader>rc keymap")
            local prefixes_before = vim.deepcopy(reg.get("reload_prefixes"))
            reload_cb()

            local watcher = _G.core_theme_watcher
            if watcher and not watcher:is_closing() then watcher:close() end
            local timer = _G.core_idle_timer
            if timer then
              timer:stop()
              if not timer:is_closing() then timer:close() end
            end

            return {
              msgs = msgs,
              prefixes_before = prefixes_before,
              dsoman_cleared = (package.loaded["dsoman24.style"]._sentinel == nil),
              work_cleared = (package.loaded["work_helper.x"] == nil),
            }
            """
        )
        d = res.data
        self.assertEqual(d["prefixes_before"], ["^work_helper%."])
        self.assertTrue(d["dsoman_cleared"])
        self.assertTrue(d["work_cleared"])
        self.assertFalse(any("provided twice" in m["msg"] for m in d["msgs"]), d["msgs"])

    def test_style_fix_waits_for_async_formatter_downstream_lsp_and_attach_grace(self) -> None:
        runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)
        repo = make_git_repo(self.iso.root / "repo", self.iso)
        py_file = repo / "app.py"
        py_file.write_text("x=1\n", encoding="utf-8")
        py_late = repo / "late.py"
        py_late.write_text("y=2\n", encoding="utf-8")
        rs_file = repo / "main.rs"
        rs_file.write_text("fn main(){}\n", encoding="utf-8")
        txt_file = repo / "notes.txt"
        txt_file.write_text("hello\n", encoding="utf-8")

        res = runner.run_lua(
            f"""
            local msgs = _T.capture_notify()
            require("core.options")
            require("core.lsp")
            local style = require("dsoman24.style")

            local py_path = {str(py_file)!r}
            local py_late_path = {str(py_late)!r}
            local rs_path = {str(rs_file)!r}

            local ruff_ready = false
            local late_ruff_attached = false
            local late_ruff_ready = false
            local rust_ready = false

            vim.lsp.get_clients = function(filter)
              local b = filter and filter.bufnr
              local name = b and vim.api.nvim_buf_get_name(b) or ""
              if name == py_path then
                return {{
                  {{ name = "basedpyright", initialized = true, supports_method = function() return false end }},
                  {{ name = "ruff", initialized = ruff_ready, supports_method = function(_, m) return m == "textDocument/formatting" end }},
                }}
              elseif name == py_late_path then
                local list = {{
                  {{ name = "basedpyright", initialized = true, supports_method = function() return false end }},
                }}
                if late_ruff_attached then
                  table.insert(list, {{
                    name = "ruff",
                    initialized = late_ruff_ready,
                    supports_method = function(_, m) return m == "textDocument/formatting" end,
                  }})
                end
                return list
              elseif name == rs_path then
                return {{
                  {{ name = "rust_analyzer", initialized = rust_ready, supports_method = function(_, m) return m == "textDocument/formatting" end }},
                }}
              end
              return {{}}
            end

            vim.defer_fn(function()
              ruff_ready = true
              late_ruff_attached = true
              rust_ready = true
            end, 120)
            vim.defer_fn(function()
              late_ruff_ready = true
            end, 220)

            -- Legacy servers argument remains accepted for backwards compatibility.
            vim.cmd.edit(py_path)
            style.setup({{ basedpyright = "basedpyright-langserver", ruff = "ruff" }})
            style.fix({{ basedpyright = "basedpyright-langserver", ruff = "ruff" }})

            return {{
              has_cmd = (vim.fn.exists(":Fix") == 2),
              msgs = msgs,
            }}
            """
        )
        d = res.data
        self.assertTrue(d["has_cmd"])
        self.assertEqual(
            d["msgs"],
            [{"msg": "Fix: formatted 3 file(s); no formatter for:\n  repo/notes.txt"}],
        )

    def test_tex_skips_missing_texlab_gates_skim_and_avoids_augroup_leak(self) -> None:
        runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)
        tex1 = self.iso.root / "a.tex"
        tex2 = self.iso.root / "b.tex"
        tex1.write_text("\\documentclass{article}\n", encoding="utf-8")
        tex2.write_text("\\documentclass{article}\n", encoding="utf-8")

        res = runner.run_lua(
            f"""
            require("core.options")
            vim.cmd("filetype plugin indent on")
            local orig_exec = vim.fn.executable
            local exec_texlab, exec_skim = 0, 0
            vim.fn.executable = function(bin)
              if bin == "texlab" then return exec_texlab end
              if bin:match("Skim") then return exec_skim end
              return orig_exec(bin)
            end

            local function lhs_list(buf)
              local out = {{}}
              for _, m in ipairs(vim.api.nvim_buf_get_keymap(buf, "n")) do
                if m.lhs:match("^ l") then table.insert(out, m.lhs) end
              end
              table.sort(out)
              return out
            end

            -- 1. Missing texlab + missing Skim: setup() registers nothing, texlab cfg omits forwardSearch
            package.loaded["dsoman24.tex"] = nil
            local tex_none = require("dsoman24.tex")
            tex_none.setup()
            vim.cmd.edit({str(tex1)!r})
            local b_none = vim.api.nvim_get_current_buf()
            local res_none = {{
              has_skim_cmd = (vim.fn.exists(":TexSetupSkim") == 2),
              maps = lhs_list(b_none),
              build_cfg = tex_none.texlab.settings.texlab.build,
              fwd_cfg = tex_none.texlab.settings.texlab.forwardSearch,
            }}
            vim.cmd("bwipeout! " .. b_none)

            -- 2. texlab present, Skim missing (Linux/SSH): lb/lc mapped, lv/lo/TexSetupSkim absent, no leaked augroups
            exec_texlab, exec_skim = 1, 0
            package.loaded["dsoman24.tex"] = nil
            local tex_linux = require("dsoman24.tex")
            tex_linux.setup()
            vim.cmd.edit({str(tex1)!r})
            local b1 = vim.api.nvim_get_current_buf()
            vim.cmd.edit({str(tex2)!r})
            local b2 = vim.api.nvim_get_current_buf()
            local maps_linux = lhs_list(b2)
            local ac_before = #vim.api.nvim_get_autocmds({{ group = "dsoman24.tex", event = "BufWritePost" }})
            vim.cmd("bwipeout! " .. b1 .. " " .. b2)
            local ac_after = #vim.api.nvim_get_autocmds({{ group = "dsoman24.tex", event = "BufWritePost" }})
            local leaked = {{}}
            for name in vim.fn.execute("augroup"):gmatch("dsoman24%.tex%.build%.%d+") do
              table.insert(leaked, name)
            end
            local res_linux = {{
              has_skim_cmd = (vim.fn.exists(":TexSetupSkim") == 2),
              maps = maps_linux,
              ac_before = ac_before,
              ac_after = ac_after,
              leaked = leaked,
            }}

            -- 3. texlab + Skim present (macOS): forwardSearch enabled, TexSetupSkim & all 4 maps registered
            exec_texlab, exec_skim = 1, 1
            package.loaded["dsoman24.tex"] = nil
            local tex_mac = require("dsoman24.tex")
            tex_mac.setup()
            vim.cmd.edit({str(tex1)!r})
            local b_mac = vim.api.nvim_get_current_buf()
            local res_mac = {{
              has_skim_cmd = (vim.fn.exists(":TexSetupSkim") == 2),
              maps = lhs_list(b_mac),
              build_cfg = tex_mac.texlab.settings.texlab.build,
              has_fwd = (tex_mac.texlab.settings.texlab.forwardSearch ~= nil),
            }}

            return {{ none = res_none, linux = res_linux, mac = res_mac }}
            """
        )
        d = res.data
        self.assertFalse(d["none"]["has_skim_cmd"])
        self.assertEqual(d["none"]["maps"], [])
        self.assertEqual(d["none"]["build_cfg"], {"onSave": False})
        self.assertIsNone(d["none"].get("fwd_cfg"))

        self.assertFalse(d["linux"]["has_skim_cmd"])
        self.assertEqual(d["linux"]["maps"], [" lb", " lc"])
        self.assertEqual(d["linux"]["ac_before"], 2)
        self.assertEqual(d["linux"]["ac_after"], 0)
        self.assertEqual(d["linux"]["leaked"], [])

        self.assertTrue(d["mac"]["has_skim_cmd"])
        self.assertEqual(d["mac"]["maps"], [" lb", " lc", " lo", " lv"])
        self.assertEqual(d["mac"]["build_cfg"], {"onSave": False, "forwardSearchAfter": True})
        self.assertTrue(d["mac"]["has_fwd"])

    def test_dsoman24_treesitter_extends_latex_without_master_install_hack(self) -> None:
        runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)
        res = runner.run_lua(
            """
            local spec = require("dsoman24.plugins.nvim-treesitter")
            local orig_exec = vim.fn.executable
            local has_cli = 1
            vim.fn.executable = function(bin)
              if bin == "tree-sitter" then return has_cli end
              return orig_exec(bin)
            end

            -- Sentinel to fail if dsoman24 tries to require master-only nvim-treesitter.install
            local install_loaded = false
            package.preload["nvim-treesitter.install"] = function()
              install_loaded = true
              return {}
            end

            local opts_with_cli = { ensure_installed = { "lua" } }
            spec.opts(nil, opts_with_cli)

            local opts_nil = {}
            spec.opts(nil, opts_nil)

            has_cli = 0
            local opts_without_cli = { ensure_installed = { "lua" } }
            spec.opts(nil, opts_without_cli)

            vim.fn.executable = orig_exec
            return {
              repo = spec[1],
              with_cli = opts_with_cli.ensure_installed,
              from_nil = opts_nil.ensure_installed,
              without_cli = opts_without_cli.ensure_installed,
              install_loaded = install_loaded,
            }
            """
        )
        d = res.data
        self.assertEqual(d["repo"], "nvim-treesitter/nvim-treesitter")
        self.assertEqual(d["with_cli"], ["lua", "latex"])
        self.assertEqual(d["from_nil"], ["latex"])
        self.assertEqual(d["without_cli"], ["lua"])
        self.assertFalse(d["install_loaded"])


if __name__ == "__main__":
    unittest.main()
