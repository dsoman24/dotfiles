return {
  "maxmx03/solarized.nvim",
  -- Before anything else (snacks is 1000), so no plugin flashes default colors.
  lazy = false,
  priority = 10000,
  opts = {},
  config = function(_, opts)
    vim.o.background = "dark"
    require("solarized").setup(opts)
    vim.cmd.colorscheme("solarized")
  end,
}
