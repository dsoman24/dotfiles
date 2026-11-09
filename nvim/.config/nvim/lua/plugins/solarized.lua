return {
  "maxmx03/solarized.nvim",
  -- Before anything else (snacks is 1000), so no plugin flashes default colors.
  lazy = false,
  priority = 10000,
  opts = {},
  config = function(_, opts)
    -- 'background' is set by core.theme (light or dark, from the terminal).
    require("solarized").setup(opts)
    vim.cmd.colorscheme("solarized")
  end,
}
