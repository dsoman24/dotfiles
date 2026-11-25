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

            -- Verify all 14 exact LHS, RHS callbacks, and nowait=1
            local direct_rhs = {
              ["K"] = vim.lsp.buf.hover,
              ["gd"] = vim.lsp.buf.definition,
              ["gD"] = vim.lsp.buf.declaration,
              ["gi"] = vim.lsp.buf.implementation,
              ["gr"] = vim.lsp.buf.references,
              ["gs"] = vim.lsp.buf.signature_help,
              ["gt"] = vim.lsp.buf.type_definition,
              ["g0"] = vim.lsp.buf.document_symbol,
              ["gW"] = vim.lsp.buf.workspace_symbol,
              [" rn"] = vim.lsp.buf.rename,
              [" ca"] = vim.lsp.buf.code_action,
            }
            local rhs_matches = true
            for lhs, fn in pairs(direct_rhs) do
              if not buf_maps[lhs] or buf_maps[lhs].cb ~= fn then
                rhs_matches = false
              end
            end
            local all_nowait = true
            for _, info in pairs(buf_maps) do
              if info.nowait ~= 1 then all_nowait = false end
            end

            -- Trigger <leader>cf, [d, ]d
            buf_maps[" cf"].cb()
            buf_maps["[d"].cb()
            buf_maps["]d"].cb()

            -- 1. Normal buffer + false-positive conflict markers -> formats on BufWritePre
            vim.api.nvim_buf_set_lines(buf, 0, -1, false, {
              "local a = 1",
              "=======",
              "  <<<<<<< indented",
              "<<<<<<<foo",
            })
            vim.api.nvim_exec_autocmds("BufWritePre", { buffer = buf })
            local fmt_normal = fmt_calls
            local fmt_bufnr_ok = (_G._last_fmt and _G._last_fmt.bufnr == buf)
            local filter_yes_method, filter_yes_buf = nil, nil
            local filter_yes = _G._last_fmt.filter({
              supports_method = function(_, method, b)
                filter_yes_method = method
                filter_yes_buf = b
                return true
              end,
            })
            local filter_no = _G._last_fmt.filter({
              supports_method = function() return false end,
            })

            -- 2. supports_fmt = false -> skips format without warning
            supports_fmt = false
            vim.api.nvim_exec_autocmds("BufWritePre", { buffer = buf })
            local fmt_unsupported = fmt_calls
            supports_fmt = true

            -- 3. Autosaving -> skips format
            vim.b[buf].autosaving = true
            vim.api.nvim_exec_autocmds("BufWritePre", { buffer = buf })
            vim.b[buf].autosaving = nil
            local fmt_autosave = fmt_calls

            -- 4. Conflict markers (standard, bare <<<<<<<, lone >>>>>>>) -> skip format + WARN (3)
            vim.api.nvim_buf_set_lines(buf, 0, -1, false, { "<<<<<<< HEAD", "a", "=======", "b", ">>>>>>> branch" })
            vim.api.nvim_exec_autocmds("BufWritePre", { buffer = buf })
            vim.api.nvim_buf_set_lines(buf, 0, -1, false, { "<<<<<<<" })
            vim.api.nvim_exec_autocmds("BufWritePre", { buffer = buf })
            vim.api.nvim_buf_set_lines(buf, 0, -1, false, { ">>>>>>>" })
            vim.api.nvim_exec_autocmds("BufWritePre", { buffer = buf })
            local fmt_conflict = fmt_calls

            -- 5. CursorHold highlights; CursorMoved, InsertEnter, BufLeave all clear_references()
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })
            vim.api.nvim_exec_autocmds("CursorMoved", { buffer = buf })
            local clear_after_moved = clear_calls
            vim.api.nvim_exec_autocmds("InsertEnter", { buffer = buf })
            local clear_after_insert = clear_calls
            vim.api.nvim_exec_autocmds("BufLeave", { buffer = buf })
            local clear_after_leave = clear_calls
            supports_hl = false
            vim.api.nvim_exec_autocmds("CursorHold", { buffer = buf })

            local lhs_list = {}
            for k in pairs(buf_maps) do table.insert(lhs_list, k) end
            table.sort(lhs_list)

            return {
              lhs_list = lhs_list,
              rhs_matches = rhs_matches,
              all_nowait = all_nowait,
              ca_apply = ca_args and ca_args.apply,
              diag_jumps = diag_jumps,
              fmt_normal = fmt_normal,
              fmt_bufnr_ok = fmt_bufnr_ok,
              filter_yes = filter_yes,
              filter_no = filter_no,
              filter_yes_method = filter_yes_method,
              filter_yes_buf_ok = (filter_yes_buf == buf),
              fmt_unsupported = fmt_unsupported,
              fmt_autosave = fmt_autosave,
              fmt_conflict = fmt_conflict,
              fmt_timeout = _G._last_fmt and _G._last_fmt.timeout_ms,
              hl_calls = hl_calls,
              clear_after_moved = clear_after_moved,
              clear_after_insert = clear_after_insert,
              clear_after_leave = clear_after_leave,
              msgs = msgs,
            }
            """
        )
        d = res.data
        expected_lhs = sorted(
            ["K", "gd", "gD", "gi", "gr", "gs", "gt", "g0", "gW", " rn", " ca", " cf", "[d", "]d"]
        )
        self.assertEqual(d["lhs_list"], expected_lhs)
        self.assertTrue(d["rhs_matches"])
        self.assertTrue(d["all_nowait"])
        self.assertTrue(d["ca_apply"])
        self.assertEqual(d["diag_jumps"], [{"count": -1, "float": True}, {"count": 1, "float": True}])
        self.assertEqual(d["fmt_normal"], 1)
        self.assertTrue(d["fmt_bufnr_ok"])
        self.assertTrue(d["filter_yes"])
        self.assertFalse(d["filter_no"])
        self.assertEqual(d["filter_yes_method"], "textDocument/formatting")
        self.assertTrue(d["filter_yes_buf_ok"])
        self.assertEqual(d["fmt_unsupported"], 1)
        self.assertEqual(d["fmt_autosave"], 1)
        self.assertEqual(d["fmt_conflict"], 1)
        self.assertEqual(d["fmt_timeout"], 1000)
        self.assertEqual(d["hl_calls"], 1)
        self.assertEqual(d["clear_after_moved"], 1)
        self.assertEqual(d["clear_after_insert"], 2)
        self.assertEqual(d["clear_after_leave"], 3)
        warn_msgs = [m for m in d["msgs"] if "Conflict markers present" in m["msg"]]
        self.assertEqual(len(warn_msgs), 3)
        self.assertTrue(all(m["level"] == 3 for m in warn_msgs))

    def test_setup_deletes_defaults_dispatches_hook_idempotency_and_lspattach(self) -> None:
        res = self.runner.run_lua(
            """
            require("core.options")
            local reg = require("core.registry")
            local lsp = require("core.lsp")
            package.loaded["cmp_nvim_lsp"] = {
              default_capabilities = function()
                return { textDocument = { completion = { _setup_cap_marker = true } } }
              end,
            }

            local hook_calls = 0
            reg.on("lsp.setup", function(ctx)
              assert(type(ctx.on_attach) == "function")
              assert(type(ctx.capabilities) == "table")
              hook_calls = hook_calls + 1
            end)

            local existing_buf = vim.api.nvim_get_current_buf()
            vim.lsp.get_clients = function()
              return {
                { attached_buffers = { [existing_buf] = true, [99999] = true } },
                { id = 2 }, -- attached_buffers = nil must not crash
              }
            end

            lsp.setup()
            lsp.setup() -- idempotent

            -- LspAttach with nil args.data must not throw (regression check)
            vim.api.nvim_exec_autocmds("LspAttach", { buffer = existing_buf })

            -- LspAttach on a brand-new buffer with data = { client_id = 1 }
            local new_buf = vim.api.nvim_create_buf(true, false)
            local seen_client_id = nil
            local orig_get_client = vim.lsp.get_client_by_id
            vim.lsp.get_client_by_id = function(id)
              seen_client_id = id
              return { id = id }
            end
            vim.api.nvim_exec_autocmds("LspAttach", { buffer = new_buf, data = { client_id = 1 } })
            vim.lsp.get_client_by_id = orig_get_client

            local gr_targets = { grn = true, gra = true, grr = true, gri = true, grt = true }
            local gr_left_n = {}
            for _, m in ipairs(vim.api.nvim_get_keymap("n")) do
              if gr_targets[m.lhs] then table.insert(gr_left_n, m.lhs) end
            end
            local gra_left_x = false
            for _, m in ipairs(vim.api.nvim_get_keymap("x")) do
              if m.lhs == "gra" then gra_left_x = true end
            end

            local star_cfg = vim.lsp.config["*"]
            local star_cap_marker = star_cfg
              and star_cfg.capabilities
              and star_cfg.capabilities.textDocument
              and star_cfg.capabilities.textDocument.completion
              and star_cfg.capabilities.textDocument.completion._setup_cap_marker

            local aucmds = vim.api.nvim_get_autocmds({ group = "core.lsp" })
            local buf_aucmds = vim.api.nvim_get_autocmds({ group = "core.lsp." .. existing_buf })

            return {
              hook_calls = hook_calls,
              gr_left_n = gr_left_n,
              gra_left_x = gra_left_x,
              star_cap_marker = star_cap_marker,
              seen_client_id = seen_client_id,
              new_buf_map_count = #vim.api.nvim_buf_get_keymap(new_buf, "n"),
              core_lsp_aucmd_count = #aucmds,
              buf_aucmd_count = #buf_aucmds,
              has_k_map = #vim.api.nvim_buf_get_keymap(existing_buf, "n") == 14,
            }
            """
        )
        d = res.data
        self.assertEqual(d["hook_calls"], 2)
        self.assertEqual(d["gr_left_n"], [])
        self.assertFalse(d["gra_left_x"])
        self.assertTrue(d["star_cap_marker"])
        self.assertEqual(d["seen_client_id"], 1)
        self.assertEqual(d["new_buf_map_count"], 14)
        self.assertEqual(d["core_lsp_aucmd_count"], 1)
        self.assertEqual(d["buf_aucmd_count"], 5)  # BufWritePre, CursorHold, CursorMoved, InsertEnter, BufLeave
        self.assertTrue(d["has_k_map"])


if __name__ == "__main__":
    unittest.main()
