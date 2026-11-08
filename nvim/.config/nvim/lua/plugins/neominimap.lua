return {
  "Isrothy/neominimap.nvim",
  -- neominimap configures itself from vim.g.neominimap and manages its own
  -- loading; it is not meant to be lazy-loaded.
  lazy = false,
  init = function()
    vim.g.neominimap = {
      auto_enable = false, -- off until <leader>mt
      layout = "float", -- floats on the right edge of each window
      -- Same 500KB threshold as core big-file mode.
      buf_filter = function(buf)
        return not require("core.options").is_big(buf)
      end,
    }
  end,
  keys = {
    { "<leader>mt", "<cmd>Neominimap Toggle<cr>", desc = "Toggle minimap" },
    { "<leader>mf", "<cmd>Neominimap ToggleFocus<cr>", desc = "Focus minimap" },
  },
}
