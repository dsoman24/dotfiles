return {
  "Bekaboo/dropbar.nvim",
  event = { "BufReadPost", "BufNewFile" },
  -- dropbar's default sources already give: file, then LSP symbols (or
  -- treesitter without a server); headings in markdown; the terminal name in
  -- terminals. Only the path is narrowed to the basename.
  opts = {
    sources = {
      path = { max_depth = 1 },
    },
  },
}
