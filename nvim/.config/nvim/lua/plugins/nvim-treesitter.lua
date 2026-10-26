return {
  "nvim-treesitter/nvim-treesitter",
  branch = "master",
  build = ":TSUpdate",
  event = { "BufReadPost", "BufNewFile" },
  cmd = { "TSInstall", "TSUpdate", "TSInstallInfo" },
  main = "nvim-treesitter.configs",
  opts = {
    -- Missing parsers install themselves on first start.
    ensure_installed = {
      "markdown",
      "markdown_inline",
      "lua",
      "vim",
      "vimdoc",
      "go",
      "python",
      "cpp",
      "c",
      "java",
      "kotlin",
      "proto",
      "bash",
      "json",
      "yaml",
    },
    highlight = {
      enable = true,
      -- Same 500KB threshold as core big-file mode.
      disable = function(_, buf)
        return require("core.options").is_big(buf)
      end,
    },
  },
}
