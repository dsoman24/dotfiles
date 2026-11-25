"""Unit tests for nvim/.config/nvim/lua/core/keymaps.lua."""

from __future__ import annotations

import unittest

from tests.common import IsolatedEnv
from tests.nvim.helpers import NvimRunner, requires_nvim


@requires_nvim((0, 11))
class TestCoreKeymaps(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_keys_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=True)

    def test_toggles_yank_path_move_divider_and_buffer_cycling(self) -> None:
        sample = self.iso.root / "sample.lua"
        sample.write_text("return 1\n", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            local msgs = _T.capture_notify()
            require("core.options")
            require("core.keymaps")

            local function km_cb(lhs)
              for _, m in ipairs(vim.api.nvim_get_keymap("n")) do
                if m.lhs == lhs then return m.callback end
              end
              error("missing keymap: " .. lhs)
            end

            -- Toggles: <leader>th and <leader>tr
            local hl0 = vim.o.hlsearch
            km_cb(" th")()
            local hl1 = vim.o.hlsearch
            local rnu0 = vim.wo.relativenumber
            km_cb(" tr")()
            local rnu1 = vim.wo.relativenumber

            -- <leader>yp on unnamed warns; on real file sets " register to :p path
            km_cb(" yp")()
            vim.cmd.edit({str(sample)!r})
            km_cb(" yp")()
            local reg_unnamed = vim.fn.getreg('"')

            -- move_divider: single window no-op, 2-pane horizontal grows by 5
            local w_single = vim.api.nvim_win_get_width(0)
            km_cb("<M-l>")()
            local w_single_after = vim.api.nvim_win_get_width(0)
            vim.cmd.vsplit()
            vim.cmd.wincmd("h") -- left pane
            local w_left0 = vim.api.nvim_win_get_width(0)
            km_cb("<M-l>")()
            local w_left1 = vim.api.nvim_win_get_width(0)

            -- <Tab> delegates to :BufferLineCycleNext when defined
            local bl_calls = 0
            vim.api.nvim_create_user_command("BufferLineCycleNext", function() bl_calls = bl_calls + 1 end, {{}})
            km_cb("<Tab>")()

            return {{
              hl_toggled = (hl0 ~= hl1),
              rnu_toggled = (rnu0 ~= rnu1),
              reg_unnamed = reg_unnamed,
              w_single_same = (w_single == w_single_after),
              w_delta = (w_left1 - w_left0),
              bl_calls = bl_calls,
              msgs = msgs,
            }}
            """
        )
        d = res.data
        self.assertTrue(d["hl_toggled"])
        self.assertTrue(d["rnu_toggled"])
        self.assertEqual(d["reg_unnamed"], str(sample))
        self.assertTrue(d["w_single_same"])
        self.assertEqual(d["w_delta"], 5)
        self.assertEqual(d["bl_calls"], 1)
        self.assertTrue(any("Buffer has no file" in m["msg"] for m in d["msgs"]))

    def test_leader_bd_cancel_save_and_discard_does_not_autosave(self) -> None:
        # Regression test for HIGH bug: <leader>bd Discard must NOT let BufLeave autosave write edits to disk!
        discard_file = self.iso.root / "discard_me.txt"
        discard_file.write_text("original_disk\n", encoding="utf-8")
        save_file = self.iso.root / "save_me.txt"
        save_file.write_text("before_save\n", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            local msgs = _T.capture_notify()
            require("core.options")
            require("core.keymaps")

            local bd_cb
            for _, m in ipairs(vim.api.nvim_get_keymap("n")) do
              if m.desc == "Close buffer" then bd_cb = m.callback end
            end
            assert(bd_cb)

            -- 1. Cancel on modified buffer stays on same buffer, no stray buffer
            vim.cmd.edit({str(discard_file)!r})
            local b_disc = vim.api.nvim_get_current_buf()
            vim.api.nvim_buf_set_lines(b_disc, 0, -1, false, {{ "SHOULD_BE_DISCARDED" }})
            vim.fn.confirm = function() return 3 end -- Cancel
            local n_before = #vim.api.nvim_list_bufs()
            bd_cb()
            local stayed_on_cancel = (vim.api.nvim_get_current_buf() == b_disc)
            local same_count_on_cancel = (#vim.api.nvim_list_bufs() == n_before)

            -- 2. Discard (choice=2): closes buffer AND disk still has "original_disk"!
            vim.fn.confirm = function() return 2 end
            bd_cb()
            local disc_deleted = (not vim.bo[b_disc].buflisted and not vim.api.nvim_buf_is_loaded(b_disc))

            -- 3. Save (choice=1) on named modified file writes to disk & closes buffer
            vim.cmd.edit({str(save_file)!r})
            local b_save = vim.api.nvim_get_current_buf()
            vim.api.nvim_buf_set_lines(b_save, 0, -1, false, {{ "after_save" }})
            vim.fn.confirm = function() return 1 end
            bd_cb()
            local save_deleted = (not vim.bo[b_save].buflisted and not vim.api.nvim_buf_is_loaded(b_save))

            -- 4. Save error on unnamed [No Name] aborts without switching/creating stray buffer
            local b_unnamed = vim.api.nvim_get_current_buf()
            vim.api.nvim_buf_set_lines(b_unnamed, 0, -1, false, {{ "no filename" }})
            vim.fn.confirm = function() return 1 end
            bd_cb()
            local stayed_on_save_err = (vim.api.nvim_get_current_buf() == b_unnamed)

            -- 5. Unlisted buffer is a no-op
            vim.bo[b_unnamed].modified = false
            vim.bo[b_unnamed].buflisted = false
            bd_cb()
            local unlisted_stayed = (vim.api.nvim_get_current_buf() == b_unnamed)

            return {{
              stayed_on_cancel = stayed_on_cancel,
              same_count_on_cancel = same_count_on_cancel,
              disc_deleted = disc_deleted,
              save_deleted = save_deleted,
              stayed_on_save_err = stayed_on_save_err,
              unlisted_stayed = unlisted_stayed,
              msgs = msgs,
            }}
            """
        )
        d = res.data
        self.assertTrue(d["stayed_on_cancel"])
        self.assertTrue(d["same_count_on_cancel"])
        self.assertTrue(d["disc_deleted"])
        self.assertEqual(discard_file.read_text(encoding="utf-8"), "original_disk\n")
        self.assertTrue(d["save_deleted"])
        self.assertEqual(save_file.read_text(encoding="utf-8"), "after_save\n")
        self.assertTrue(d["stayed_on_save_err"])
        self.assertTrue(d["unlisted_stayed"])

    def test_leader_rc_reload_clears_core_and_prefixes_and_handles_empty_myvimrc(self) -> None:
        res = self.runner.run_lua(
            """
            local msgs = _T.capture_notify()
            local reg = require("core.registry")
            reg.provide("reload_prefixes", { "^custom_ns%." })
            package.loaded["custom_ns.mod"] = { stale = true }
            package.loaded["plugins.keep_me"] = { kept = true }
            local old_timer = _G.core_idle_timer

            local rc_cb
            for _, m in ipairs(vim.api.nvim_get_keymap("n")) do
              if m.desc == "Reload configuration" then rc_cb = m.callback end
            end
            assert(rc_cb)
            rc_cb()

            return {
              custom_cleared = (package.loaded["custom_ns.mod"] == nil),
              plugin_kept = (package.loaded["plugins.keep_me"] ~= nil),
              old_timer_closed = old_timer:is_closing(),
              notified = any_msg,
              msgs = msgs,
            }
            """,
            load_init=True,
            extra_env={"NVIM_DISABLE_LAYERS": "dsoman24", "MYVIMRC": ""},
        )
        d = res.data
        self.assertTrue(d["custom_cleared"])
        self.assertTrue(d["plugin_kept"])
        self.assertTrue(d["old_timer_closed"])
        self.assertTrue(any("Configuration reloaded!" in m["msg"] for m in d["msgs"]))


if __name__ == "__main__":
    unittest.main()
