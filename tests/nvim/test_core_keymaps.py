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

    def test_static_maps_toggles_yank_path_move_divider_and_buffer_cycling(self) -> None:
        sample = self.iso.root / "sample.lua"
        sample.write_text("return 1\n", encoding="utf-8")
        other = self.iso.root / "other.lua"
        other.write_text("return 2\n", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            -- In-memory clipboard stub so setreg("+", ...) never touches host pbcopy
            local fake_clip = {{}}
            vim.g.clipboard = {{
              name = "mem",
              copy = {{
                ["+"] = function(lines) fake_clip["+"] = lines end,
                ["*"] = function(lines) fake_clip["*"] = lines end,
              }},
              paste = {{
                ["+"] = function() return fake_clip["+"] or {{ "" }}, "v" end,
                ["*"] = function() return fake_clip["*"] or {{ "" }}, "v" end,
              }},
            }}

            local msgs = _T.capture_notify()
            require("core.options")
            require("core.keymaps")

            local function find_map(mode, lhs)
              for _, m in ipairs(vim.api.nvim_get_keymap(mode)) do
                if m.lhs == lhs then return m end
              end
              return nil
            end
            local function km_cb(lhs)
              local m = find_map("n", lhs)
              assert(m and m.callback, "missing keymap: " .. lhs)
              return m.callback
            end

            -- Verify static maps (<leader>nh, gy in n/x without gyy, <leader>|, <leader>-, <S-Arrows>)
            local static_maps = {{
              nh = find_map("n", " nh") and find_map("n", " nh").rhs,
              gy_n = find_map("n", "gy") and find_map("n", "gy").rhs,
              gy_x = find_map("x", "gy") and find_map("x", "gy").rhs,
              gyy_n = find_map("n", "gyy") ~= nil,
              gyy_x = find_map("x", "gyy") ~= nil,
              vsplit = find_map("n", " |") and find_map("n", " |").rhs,
              hsplit = find_map("n", " -") and find_map("n", " -").rhs,
              s_left = find_map("n", "<S-Left>") and find_map("n", "<S-Left>").rhs,
              s_down = find_map("n", "<S-Down>") and find_map("n", "<S-Down>").rhs,
              s_up = find_map("n", "<S-Up>") and find_map("n", "<S-Up>").rhs,
              s_right = find_map("n", "<S-Right>") and find_map("n", "<S-Right>").rhs,
            }}

            -- Toggles: <leader>th and <leader>tr
            local hl0 = vim.o.hlsearch
            km_cb(" th")()
            local hl1 = vim.o.hlsearch
            local rnu0 = vim.wo.relativenumber
            km_cb(" tr")()
            local rnu1 = vim.wo.relativenumber

            -- <leader>yp on unnamed warns (WARN=3); on real file sets " and + registers + notifies
            km_cb(" yp")()
            local warn_msg = msgs[#msgs]
            vim.cmd.edit({str(sample)!r})
            km_cb(" yp")()
            local yank_msg = msgs[#msgs]
            local reg_unnamed = vim.fn.getreg('"')
            local reg_plus = vim.fn.getreg("+")

            -- move_divider: single window no-op for all 4 keys
            vim.o.columns = 120
            vim.o.lines = 40
            local w_single = vim.api.nvim_win_get_width(0)
            local h_single = vim.api.nvim_win_get_height(0)
            km_cb("<M-h>")(); km_cb("<M-j>")(); km_cb("<M-k>")(); km_cb("<M-l>")()
            local single_noop = (
              vim.api.nvim_win_get_width(0) == w_single
              and vim.api.nvim_win_get_height(0) == h_single
            )

            -- 3-pane vsplit: left | mid | right
            vim.cmd.vsplit()
            vim.cmd.vsplit()
            vim.cmd.wincmd("=")
            vim.cmd.wincmd("t") -- top-left = left pane
            local win_left = vim.api.nvim_get_current_win()
            vim.cmd.wincmd("l")
            local win_mid = vim.api.nvim_get_current_win()
            vim.cmd.wincmd("l")
            local win_right = vim.api.nvim_get_current_win()

            -- Left pane (only after-neighbor): <M-l> grows +5, <M-h> shrinks -5
            vim.api.nvim_set_current_win(win_left)
            local wl0 = vim.api.nvim_win_get_width(win_left)
            km_cb("<M-l>")()
            local wl_grow = vim.api.nvim_win_get_width(win_left) - wl0
            km_cb("<M-h>")()
            local wl_shrink = vim.api.nvim_win_get_width(win_left) - (wl0 + 5)

            -- Middle pane (both neighbors -> tie-breaker moves right/after divider, left unchanged)
            vim.api.nvim_set_current_win(win_mid)
            local ml0 = vim.api.nvim_win_get_width(win_left)
            local mm0 = vim.api.nvim_win_get_width(win_mid)
            local mr0 = vim.api.nvim_win_get_width(win_right)
            km_cb("<M-l>")()
            local mid_r_deltas = {{
              left = vim.api.nvim_win_get_width(win_left) - ml0,
              mid = vim.api.nvim_win_get_width(win_mid) - mm0,
              right = vim.api.nvim_win_get_width(win_right) - mr0,
            }}
            km_cb("<M-h>")()
            local mid_l_deltas = {{
              left = vim.api.nvim_win_get_width(win_left) - ml0,
              mid = vim.api.nvim_win_get_width(win_mid) - mm0,
              right = vim.api.nvim_win_get_width(win_right) - mr0,
            }}

            -- Right pane (only before-neighbor -> sign flips: <M-l> shrinks -5, <M-h> grows +5)
            vim.api.nvim_set_current_win(win_right)
            local wr0 = vim.api.nvim_win_get_width(win_right)
            km_cb("<M-l>")()
            local wr_l_delta = vim.api.nvim_win_get_width(win_right) - wr0
            km_cb("<M-h>")()
            local wr_h_delta = vim.api.nvim_win_get_width(win_right) - (wr0 + wr_l_delta)

            -- 2-pane hsplit: top / bottom
            vim.cmd.only()
            vim.cmd.split()
            vim.cmd.wincmd("k")
            local win_top = vim.api.nvim_get_current_win()
            vim.cmd.wincmd("j")
            local win_bot = vim.api.nvim_get_current_win()

            vim.api.nvim_set_current_win(win_top)
            local ht0 = vim.api.nvim_win_get_height(win_top)
            km_cb("<M-j>")()
            local ht_j_delta = vim.api.nvim_win_get_height(win_top) - ht0
            km_cb("<M-k>")()
            local ht_k_delta = vim.api.nvim_win_get_height(win_top) - (ht0 + ht_j_delta)

            vim.api.nvim_set_current_win(win_bot)
            local hb0 = vim.api.nvim_win_get_height(win_bot)
            km_cb("<M-j>")()
            local hb_j_delta = vim.api.nvim_win_get_height(win_bot) - hb0
            km_cb("<M-k>")()
            local hb_k_delta = vim.api.nvim_win_get_height(win_bot) - (hb0 + hb_j_delta)
            vim.cmd.only()

            -- <Tab> / <S-Tab> fallback to :bnext / :bprevious without BufferLine
            vim.cmd.edit({str(sample)!r})
            local b1 = vim.api.nvim_get_current_buf()
            vim.cmd.edit({str(other)!r})
            local b2 = vim.api.nvim_get_current_buf()
            km_cb("<S-Tab>")()
            local after_stab_fb = vim.api.nvim_get_current_buf()
            km_cb("<Tab>")()
            local after_tab_fb = vim.api.nvim_get_current_buf()

            -- <Tab> / <S-Tab> delegate to :BufferLineCycleNext / :BufferLineCyclePrev when defined
            local bl_next, bl_prev = 0, 0
            vim.api.nvim_create_user_command("BufferLineCycleNext", function() bl_next = bl_next + 1 end, {{}})
            vim.api.nvim_create_user_command("BufferLineCyclePrev", function() bl_prev = bl_prev + 1 end, {{}})
            km_cb("<Tab>")()
            km_cb("<S-Tab>")()

            return {{
              static_maps = static_maps,
              hl_toggled = (hl0 ~= hl1),
              rnu_toggled = (rnu0 ~= rnu1),
              warn_msg = warn_msg,
              yank_msg = yank_msg,
              reg_unnamed = reg_unnamed,
              reg_plus = reg_plus,
              single_noop = single_noop,
              wl_grow = wl_grow,
              wl_shrink = wl_shrink,
              mid_r_deltas = mid_r_deltas,
              mid_l_deltas = mid_l_deltas,
              wr_l_delta = wr_l_delta,
              wr_h_delta = wr_h_delta,
              ht_j_delta = ht_j_delta,
              ht_k_delta = ht_k_delta,
              hb_j_delta = hb_j_delta,
              hb_k_delta = hb_k_delta,
              fb_prev_to_b1 = (after_stab_fb == b1),
              fb_next_to_b2 = (after_tab_fb == b2),
              bl_next = bl_next,
              bl_prev = bl_prev,
            }}
            """
        )
        d = res.data
        sm = d["static_maps"]
        self.assertEqual(sm["nh"].lower(), "<cmd>nohlsearch<cr>")
        self.assertEqual(sm["gy_n"], '"+y')
        self.assertEqual(sm["gy_x"], '"+y')
        self.assertFalse(sm["gyy_n"])
        self.assertFalse(sm["gyy_x"])
        self.assertEqual(sm["vsplit"].lower(), "<cmd>vsplit<cr>")
        self.assertEqual(sm["hsplit"].lower(), "<cmd>split<cr>")
        self.assertEqual(sm["s_left"].lower(), "<c-w>h")
        self.assertEqual(sm["s_down"].lower(), "<c-w>j")
        self.assertEqual(sm["s_up"].lower(), "<c-w>k")
        self.assertEqual(sm["s_right"].lower(), "<c-w>l")

        self.assertTrue(d["hl_toggled"])
        self.assertTrue(d["rnu_toggled"])
        self.assertIn("Buffer has no file", d["warn_msg"]["msg"])
        self.assertEqual(d["warn_msg"]["level"], 3)
        self.assertEqual(d["yank_msg"]["msg"], f"Yanked {sample}")
        self.assertIsNone(d["yank_msg"].get("level"))
        self.assertEqual(d["reg_unnamed"], str(sample))
        self.assertEqual(d["reg_plus"], str(sample))

        self.assertTrue(d["single_noop"])
        self.assertEqual(d["wl_grow"], 5)
        self.assertEqual(d["wl_shrink"], -5)
        self.assertEqual(d["mid_r_deltas"], {"left": 0, "mid": 5, "right": -5})
        self.assertEqual(d["mid_l_deltas"], {"left": 0, "mid": 0, "right": 0})
        self.assertEqual(d["wr_l_delta"], -5)
        self.assertEqual(d["wr_h_delta"], 5)
        self.assertEqual(d["ht_j_delta"], 5)
        self.assertEqual(d["ht_k_delta"], -5)
        self.assertEqual(d["hb_j_delta"], -5)
        self.assertEqual(d["hb_k_delta"], 5)

        self.assertTrue(d["fb_prev_to_b1"])
        self.assertTrue(d["fb_next_to_b2"])
        self.assertEqual(d["bl_next"], 1)
        self.assertEqual(d["bl_prev"], 1)

    def test_leader_bd_cancel_save_discard_splits_and_edge_cases(self) -> None:
        # Regression test for HIGH bug: <leader>bd Discard must NOT let BufLeave autosave write edits to disk!
        discard_file = self.iso.root / "discard_me.txt"
        discard_file.write_text("original_disk\n", encoding="utf-8")
        save_file = self.iso.root / "save_me.txt"
        save_file.write_text("before_save\n", encoding="utf-8")
        keep_file = self.iso.root / "keep_me.txt"
        keep_file.write_text("keep\n", encoding="utf-8")
        clean_file = self.iso.root / "clean.txt"
        clean_file.write_text("clean\n", encoding="utf-8")
        wipe_file = self.iso.root / "wipe.txt"
        wipe_file.write_text("wipe\n", encoding="utf-8")
        hook_file = self.iso.root / "writecmd.txt"
        hook_file.write_text("hook\n", encoding="utf-8")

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

            local confirm_calls = 0
            local next_choice = 3
            vim.fn.confirm = function()
              confirm_calls = confirm_calls + 1
              return next_choice
            end

            -- 1. Cancel (choice=3) and Esc (choice=0) on modified buffer stay on same buffer
            vim.cmd.edit({str(discard_file)!r})
            local b_disc = vim.api.nvim_get_current_buf()
            vim.api.nvim_buf_set_lines(b_disc, 0, -1, false, {{ "SHOULD_BE_DISCARDED" }})
            local n_before = #vim.api.nvim_list_bufs()
            next_choice = 3
            bd_cb()
            local stayed_on_cancel = (vim.api.nvim_get_current_buf() == b_disc)
            local same_count_on_cancel = (#vim.api.nvim_list_bufs() == n_before)

            next_choice = 0
            bd_cb()
            local stayed_on_esc = (vim.api.nvim_get_current_buf() == b_disc)

            -- 2. Discard (choice=2): closes buffer AND disk still has "original_disk"!
            next_choice = 2
            bd_cb()
            local disc_deleted = (not vim.bo[b_disc].buflisted and not vim.api.nvim_buf_is_loaded(b_disc))

            -- 3. Save (choice=1) on named modified file writes to disk & closes buffer
            vim.cmd.edit({str(save_file)!r})
            local b_save = vim.api.nvim_get_current_buf()
            vim.api.nvim_buf_set_lines(b_save, 0, -1, false, {{ "after_save" }})
            next_choice = 1
            bd_cb()
            local save_deleted = (not vim.bo[b_save].buflisted and not vim.api.nvim_buf_is_loaded(b_save))

            -- 4. Save error on unnamed [No Name] notifies ERROR (level 4) and aborts
            local b_unnamed = vim.api.nvim_get_current_buf()
            local msgs_before_err = #msgs
            vim.api.nvim_buf_set_lines(b_unnamed, 0, -1, false, {{ "no filename" }})
            next_choice = 1
            bd_cb()
            local stayed_on_save_err = (vim.api.nvim_get_current_buf() == b_unnamed)
            local save_err_msg = (#msgs > msgs_before_err) and msgs[#msgs] or nil

            -- 5. Unlisted buffer is a no-op
            vim.bo[b_unnamed].modified = false
            vim.bo[b_unnamed].buflisted = false
            bd_cb()
            local unlisted_stayed = (vim.api.nvim_get_current_buf() == b_unnamed)

            -- 6. Unmodified close does NOT call confirm; #others > 0 cycles via cycle(-1); split count preserved
            vim.cmd.edit({str(keep_file)!r})
            local b_keep = vim.api.nvim_get_current_buf()
            vim.cmd.vsplit()
            local wins_before = #vim.api.nvim_tabpage_list_wins(0)
            vim.cmd.edit({str(clean_file)!r})
            local b_clean = vim.api.nvim_get_current_buf()
            local prev_cycles = 0
            vim.api.nvim_create_user_command("BufferLineCyclePrev", function()
              prev_cycles = prev_cycles + 1
              vim.cmd.bprevious()
            end, {{}})
            local confirms_before_clean = confirm_calls
            bd_cb()
            local confirms_on_clean = confirm_calls - confirms_before_clean
            local clean_deleted = (not vim.bo[b_clean].buflisted and not vim.api.nvim_buf_is_loaded(b_clean))
            local switched_to_keep = (vim.api.nvim_get_current_buf() == b_keep)
            local wins_after = #vim.api.nvim_tabpage_list_wins(0)
            vim.api.nvim_del_user_command("BufferLineCyclePrev")
            vim.cmd.only()

            -- 7. bufhidden="wipe": buffer becomes invalid on switch; must NOT error on bdelete
            vim.cmd.edit({str(wipe_file)!r})
            local b_wipe = vim.api.nvim_get_current_buf()
            vim.bo[b_wipe].bufhidden = "wipe"
            bd_cb()
            local wipe_gone = not vim.api.nvim_buf_is_valid(b_wipe)

            -- 8. BufWriteCmd leaving modified=true aborts close
            vim.cmd.edit({str(hook_file)!r})
            local b_hook = vim.api.nvim_get_current_buf()
            vim.api.nvim_create_autocmd("BufWriteCmd", {{
              buffer = b_hook,
              callback = function()
                -- Intentionally do not clear modified
              end,
            }})
            vim.api.nvim_buf_set_lines(b_hook, 0, -1, false, {{ "unsaved_by_cmd" }})
            next_choice = 1
            bd_cb()
            local stayed_on_writecmd = (vim.api.nvim_get_current_buf() == b_hook and vim.bo[b_hook].modified)

            return {{
              stayed_on_cancel = stayed_on_cancel,
              same_count_on_cancel = same_count_on_cancel,
              stayed_on_esc = stayed_on_esc,
              disc_deleted = disc_deleted,
              save_deleted = save_deleted,
              stayed_on_save_err = stayed_on_save_err,
              save_err_msg = save_err_msg,
              unlisted_stayed = unlisted_stayed,
              confirms_on_clean = confirms_on_clean,
              prev_cycles = prev_cycles,
              clean_deleted = clean_deleted,
              switched_to_keep = switched_to_keep,
              wins_preserved = (wins_before == 2 and wins_after == 2),
              wipe_gone = wipe_gone,
              stayed_on_writecmd = stayed_on_writecmd,
            }}
            """
        )
        d = res.data
        self.assertTrue(d["stayed_on_cancel"])
        self.assertTrue(d["same_count_on_cancel"])
        self.assertTrue(d["stayed_on_esc"])
        self.assertTrue(d["disc_deleted"])
        self.assertEqual(discard_file.read_text(encoding="utf-8"), "original_disk\n")
        self.assertTrue(d["save_deleted"])
        self.assertEqual(save_file.read_text(encoding="utf-8"), "after_save\n")
        self.assertTrue(d["stayed_on_save_err"])
        self.assertIsNotNone(d["save_err_msg"])
        self.assertEqual(d["save_err_msg"]["level"], 4)
        self.assertTrue(d["unlisted_stayed"])
        self.assertEqual(d["confirms_on_clean"], 0)
        self.assertEqual(d["prev_cycles"], 1)
        self.assertTrue(d["clean_deleted"])
        self.assertTrue(d["switched_to_keep"])
        self.assertTrue(d["wins_preserved"])
        self.assertTrue(d["wipe_gone"])
        self.assertTrue(d["stayed_on_writecmd"])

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

    def test_leader_rc_escapes_hyphenated_layer_name_and_uses_non_empty_myvimrc(self) -> None:
        runner = NvimRunner(self.iso, config_mode="copy", seed_fake_lazy=True)
        layer_dir = runner.config_dir / "lua" / "my-layer"
        layer_dir.mkdir(parents=True)
        (layer_dir / "layer.lua").write_text("return {}\n", encoding="utf-8")

        custom_rc = self.iso.root / "custom_init.lua"
        custom_rc.write_text("_G._custom_rc_ran = (_G._custom_rc_ran or 0) + 1\n", encoding="utf-8")

        res = runner.run_lua(
            """
            local msgs = _T.capture_notify()
            -- Simulate modules under hyphenated active layer vs non-matching Lua pattern string
            package.loaded["my-layer.sub"] = { stale = true }
            package.loaded["mlayer.sub"] = { keep = true } -- would match unescaped "^my-layer%."!

            local rc_cb
            for _, m in ipairs(vim.api.nvim_get_keymap("n")) do
              if m.desc == "Reload configuration" then rc_cb = m.callback end
            end
            assert(rc_cb)
            rc_cb()

            return {
              layer_sub_cleared = (package.loaded["my-layer.sub"] == nil),
              mlayer_kept = (package.loaded["mlayer.sub"] ~= nil),
              core_cleared = (package.loaded["core.keymaps"] == nil),
              custom_rc_ran = _G._custom_rc_ran,
              msgs = msgs,
            }
            """,
            load_init=True,
            extra_env={"NVIM_DISABLE_LAYERS": "dsoman24", "MYVIMRC": str(custom_rc)},
        )
        d = res.data
        self.assertTrue(d["layer_sub_cleared"])
        self.assertTrue(d["mlayer_kept"])
        self.assertTrue(d["core_cleared"])
        self.assertEqual(d["custom_rc_ran"], 1)
        self.assertTrue(any("Configuration reloaded!" in m["msg"] for m in d["msgs"]))


if __name__ == "__main__":
    unittest.main()
