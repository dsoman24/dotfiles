"""Unit tests for nvim/.config/nvim/lua/core/lsp.lua."""

from __future__ import annotations

import unittest

from tests.common import IsolatedEnv
from tests.nvim.helpers import NvimRunner, requires_nvim


@requires_nvim((0, 11))
class TestCoreLsp(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_lsp_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def test_capabilities_with_and_without_cmp_nvim_lsp(self) -> None:
        res = self.runner.run_lua(
            """
            local lsp = require("core.lsp")
            local c_base = lsp.capabilities()
            package.loaded["cmp_nvim_lsp"] = {
              default_capabilities = function()
                return { textDocument = { completion = { _cmp_marker = true } } }
              end,
            }
            local c_cmp = lsp.capabilities()
            return {
              has_base_td = (type(c_base.textDocument) == "table"),
              base_marker = c_base.textDocument.completion and c_base.textDocument.completion._cmp_marker,
              cmp_marker = c_cmp.textDocument.completion._cmp_marker,
            }
            """
        )
        self.assertTrue(res.data["has_base_td"])
        self.assertIsNone(res.data.get("base_marker"))
        self.assertTrue(res.data["cmp_marker"])

    def test_on_attach_keymaps_format_guards_conflict_markers_and_highlight(self) -> None:
        res = self.runner.run_lua(
            """
            local msgs = _T.capture_notify()
            require("core.options")
            local lsp = require("core.lsp")
            local buf = vim.api.nvim_get_current_buf()

            local fmt_calls = 0
            local hl_calls = 0
            local clear_calls = 0
            local ca_args = nil
            local diag_jumps = {}

            vim.lsp.buf.format = function(o) fmt_calls = fmt_calls + 1; _G._last_fmt = o end
            vim.lsp.buf.document_highlight = function() hl_calls = hl_calls + 1 end
            vim.lsp.buf.clear_references = function() clear_calls = clear_calls + 1 end
            vim.lsp.buf.code_action = function(o) ca_args = o end
            vim.diagnostic.jump = function(o) table.insert(diag_jumps, o) end

            local supports_fmt = true
            local supports_hl = true
            vim.lsp.get_clients = function()
              return {
                {
                  supports_method = function(_, method)
                    if method == "textDocument/formatting" then return supports_fmt end
                    if method == "textDocument/documentHighlight" then return supports_hl end
                    return false
                  end,
                },
              }
            end

            lsp.on_attach(nil, buf)
            local buf_maps = {}
            for _, m in ipairs(vim.api.nvim_buf_get_keymap(buf, "n")) do
              buf_maps[m.lhs] = { desc = m.desc, nowait = m.nowait, cb = m.callback }
            end

            -- Trigger <leader>cf, [d, ]d
            buf_maps[" cf"].cb()
            buf_maps["[d"].cb()
            buf_maps["]d"].cb()

            -- 1. Normal buffer -> formats on BufWritePre
            vim.api.nvim_buf_set_lines(buf, 0, -1, false, { "local a = 1", "=======", "  <<<<<<< indented" })
            vim.api.nvim_exec_autocmds("BufWritePre", { buffer = buf })
            local fmt_normal = fmt_calls

            -- 2. Autosaving -> skips format
            vim.b[buf].autosaving = true
            vim.api.nvim_exec_autocmds("BufWritePre", { buffer = buf })
            vim.b[buf].autosaving = nil
            local fmt_autosave = fmt_calls

            -- 3. Conflict markers -> skips format + warns
            vim.api.nvim_buf_set_lines(buf, 0, -1, false, { "<<<<<<< HEAD", "a", "=======", "b", ">>>>>>> branch" })
            vim.api.nvim_exec_autocmds("BufWritePre", { buffer = buf })
            local fmt_conflict = fmt_calls

            -- 4. CursorHold highlights, CursorMoved clears
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            vim.api.nvim_exec_autocmds("CursorMoved", { buffer = buf })
            supports_hl = false
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })

            local lhs_list = {}
            for k in pairs(buf_maps) do table.insert(lhs_list, k) end
            table.sort(lhs_list)

            return {
              map_count = #lhs_list,
              ca_apply = ca_args and ca_args.apply,
              diag_jumps = diag_jumps,
              fmt_normal = fmt_normal,
              fmt_autosave = fmt_autosave,
              fmt_conflict = fmt_conflict,
              fmt_timeout = _G._last_fmt and _G._last_fmt.timeout_ms,
              hl_calls = hl_calls,
              clear_calls = clear_calls,
              msgs = msgs,
            }
            """
        )
        d = res.data
        self.assertEqual(d["map_count"], 14)
        self.assertTrue(d["ca_apply"])
        self.assertEqual(d["diag_jumps"], [{"count": -1, "float": True}, {"count": 1, "float": True}])
        self.assertEqual(d["fmt_normal"], 1)
        self.assertEqual(d["fmt_autosave"], 1)
        self.assertEqual(d["fmt_conflict"], 1)
        self.assertEqual(d["fmt_timeout"], 1000)
        self.assertEqual(d["hl_calls"], 1)
        self.assertEqual(d["clear_calls"], 1)
        self.assertTrue(any("Conflict markers present" in m["msg"] for m in d["msgs"]))

    def test_setup_deletes_defaults_dispatches_hook_idempotency_and_nil_data(self) -> None:
        res = self.runner.run_lua(
            """
            require("core.options")
            local reg = require("core.registry")
            local lsp = require("core.lsp")
            local hook_calls = 0
            reg.on("lsp.setup", function(ctx)
              assert(type(ctx.on_attach) == "function")
              assert(type(ctx.capabilities) == "table")
              hook_calls = hook_calls + 1
            end)

            local existing_buf = vim.api.nvim_get_current_buf()
            vim.lsp.get_clients = function()
              return { { attached_buffers = { [existing_buf] = true, [99999] = true } } }
            end

            lsp.setup()
            lsp.setup() -- idempotent

            -- LspAttach with nil args.data must not throw (regression check)
            vim.api.nvim_exec_autocmds("LspAttach", { buffer = existing_buf })

            local gr_left = {}
            for _, m in ipairs(vim.api.nvim_get_keymap("n")) do
              if m.lhs:match("^gr[nraite]") then table.insert(gr_left, m.lhs) end
            end
            local aucmds = vim.api.nvim_get_autocmds({ group = "core.lsp" })
            local buf_aucmds = vim.api.nvim_get_autocmds({ group = "core.lsp." .. existing_buf })

            return {
              hook_calls = hook_calls,
              gr_left = gr_left,
              core_lsp_aucmd_count = #aucmds,
              buf_aucmd_count = #buf_aucmds,
              has_k_map = #vim.api.nvim_buf_get_keymap(existing_buf, "n") == 14,
            }
            """
        )
        d = res.data
        self.assertEqual(d["hook_calls"], 2)
        self.assertEqual(d["gr_left"], [])
        self.assertEqual(d["core_lsp_aucmd_count"], 1)
        self.assertEqual(d["buf_aucmd_count"], 5)  # BufWritePre, CursorHold, CursorMoved, InsertEnter, BufLeave
        self.assertTrue(d["has_k_map"])


if __name__ == "__main__":
    unittest.main()
