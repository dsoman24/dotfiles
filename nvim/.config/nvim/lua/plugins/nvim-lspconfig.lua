return {
  "neovim/nvim-lspconfig",
  event = { "BufReadPre", "BufNewFile" },
  -- cmp-nvim-lsp first, so its completion capabilities are advertised.
  dependencies = { "hrsh7th/cmp-nvim-lsp" },
  config = function()
    require("core.lsp").setup()
  end,
}
