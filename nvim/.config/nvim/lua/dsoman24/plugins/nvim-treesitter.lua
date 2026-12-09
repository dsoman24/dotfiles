--- Personal treesitter parsers on top of core's list
--- Path: lua/dsoman24/plugins/nvim-treesitter.lua

return {
  "nvim-treesitter/nvim-treesitter",
  opts = function(_, opts)
    -- Only add latex when tree-sitter CLI is present (required by
    -- nvim-treesitter main to build parsers).
    if vim.fn.executable("tree-sitter") == 1 then
      opts.ensure_installed = opts.ensure_installed or {}
      vim.list_extend(opts.ensure_installed, { "latex" })
    end
  end,
}
