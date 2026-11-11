return {
  "MeanderingProgrammer/render-markdown.nvim",
  dependencies = { "nvim-tree/nvim-web-devicons" },
  -- Off by default and loaded only by the toggle key, not on ft=markdown:
  -- lazy.nvim re-fires every FileType autocmd when an ft trigger loads a
  -- plugin, so the first markdown buffer ran its syntax and ftplugin twice.
  -- On load the plugin attaches the current buffer, and later markdown
  -- buffers through its own FileType autocmd.
  opts = { enabled = false },
  keys = {
    {
      "<leader>tm",
      function()
        require("render-markdown").toggle()
      end,
      desc = "Toggle markdown rendering",
    },
  },
}
