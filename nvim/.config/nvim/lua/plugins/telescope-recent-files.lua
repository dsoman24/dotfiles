return {
  "smartpde/telescope-recent-files",
  dependencies = { "nvim-telescope/telescope.nvim" },
  -- Spec merging: adds the extension's config to the core telescope spec.
  specs = {
    {
      "nvim-telescope/telescope.nvim",
      opts = function(_, opts)
        opts.extensions = opts.extensions or {}
        opts.extensions.recent_files = {
          -- No stat per entry: instant even on a slow (network) filesystem.
          stat_files = false,
          ignore_patterns = {
            "/COMMIT_EDITMSG$",
            "/MERGE_MSG$",
            "Related_Files",
            "^term://",
          },
        }
      end,
    },
  },
  -- telescope (a dependency) is set up first, so the extension config above
  -- is in place when the extension loads.
  config = function()
    require("telescope").load_extension("recent_files")
  end,
  keys = {
    {
      "<leader>fr",
      function()
        require("telescope").extensions.recent_files.pick()
      end,
      desc = "Recent files",
    },
  },
}
