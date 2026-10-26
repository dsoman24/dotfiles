return {
  "MeanderingProgrammer/render-markdown.nvim",
  dependencies = { "nvim-tree/nvim-web-devicons" },
  -- Renders as soon as a markdown file opens (markdown parsers ship with nvim).
  ft = "markdown",
  opts = {},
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
