--- Personal treesitter parsers on top of core's list
--- Path: lua/dsoman24/plugins/nvim-treesitter.lua

return {
  "nvim-treesitter/nvim-treesitter",
  opts = function(_, opts)
    -- The latex parser is generated from its grammar at install time, which
    -- needs the tree-sitter CLI (brew install tree-sitter-cli). Without it,
    -- skip the parser instead of failing the install on every start.
    if vim.fn.executable("tree-sitter") == 1 then
      vim.list_extend(opts.ensure_installed, { "latex" })
      -- The frozen master branch passes --no-bindings, which tree-sitter CLI
      -- 0.26+ rejects (generate no longer writes bindings at all).
      require("nvim-treesitter.install").ts_generate_args =
        { "generate", "--abi", vim.treesitter.language_version }
    end
  end,
}
