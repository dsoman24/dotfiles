local function builtin(picker, opts)
  return function()
    require("telescope.builtin")[picker](opts and opts() or nil)
  end
end

return {
  "nvim-telescope/telescope.nvim",
  cmd = "Telescope",
  dependencies = {
    "nvim-lua/plenary.nvim",
    "nvim-tree/nvim-web-devicons",
    { "nvim-telescope/telescope-fzf-native.nvim", build = "make" },
  },
  opts = function()
    local actions = require("telescope.actions")
    return {
      defaults = {
        layout_strategy = "vertical",
        path_display = { "truncate" },
      },
      pickers = {
        buffers = {
          -- Close the highlighted buffer without leaving the picker.
          mappings = {
            i = { ["<C-d>"] = actions.delete_buffer },
            n = { ["d"] = actions.delete_buffer },
          },
        },
      },
    }
  end,
  config = function(_, opts)
    local telescope = require("telescope")
    telescope.setup(opts)
    pcall(telescope.load_extension, "fzf")
  end,
  keys = {
    { "<leader>ff", builtin("find_files"), desc = "Find files" },
    {
      "<leader>fd",
      builtin("find_files", function()
        local file = vim.api.nvim_buf_get_name(0)
        local dir = (file ~= "" and vim.bo.buftype == "") and vim.fs.dirname(file) or vim.fn.getcwd()
        return {
          cwd = dir,
          prompt_title = "Files in " .. vim.fn.fnamemodify(dir, ":~"),
          -- Dotfiles too, but not the repo's own .git internals.
          hidden = true,
          file_ignore_patterns = { "^%.git/" },
        }
      end),
      desc = "Find files in current file's directory",
    },
    { "<leader>fg", builtin("live_grep"), desc = "Live grep" },
    { "<leader>fb", builtin("buffers"), desc = "Buffers" },
    { "<leader>fh", builtin("help_tags"), desc = "Help tags" },
  },
}
