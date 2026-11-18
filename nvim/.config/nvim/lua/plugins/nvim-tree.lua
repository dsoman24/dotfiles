-- Going up re-renders the parent; refuse when it is too big to list quickly.
local MAX_PARENT_ENTRIES = 2000

local function too_many_entries(dir)
  local handle = vim.uv.fs_scandir(dir)
  if not handle then
    return false
  end
  local count = 0
  -- Stop counting as soon as the limit is passed.
  while vim.uv.fs_scandir_next(handle) do
    count = count + 1
    if count > MAX_PARENT_ENTRIES then
      return true
    end
  end
  return false
end

local function guarded_dir_up()
  local api = require("nvim-tree.api")
  local root = api.tree.get_nodes().absolute_path
  local parent = vim.fs.dirname(root)
  if parent == root then
    vim.notify("Already at the filesystem root", vim.log.levels.WARN)
    return
  end
  if too_many_entries(parent) then
    vim.notify(
      ("%s has more than %d entries; not going up"):format(vim.fn.fnamemodify(parent, ":~"), MAX_PARENT_ENTRIES),
      vim.log.levels.WARN
    )
    return
  end
  api.tree.change_root_to_parent()
end

return {
  "nvim-tree/nvim-tree.lua",
  dependencies = { "nvim-tree/nvim-web-devicons" },
  cmd = { "NvimTreeToggle", "NvimTreeOpen", "NvimTreeFindFile" },
  init = function()
    -- Disable netrw before it loads at startup.
    vim.g.loaded_netrw = 1
    vim.g.loaded_netrwPlugin = 1

    -- Lazy-load nvim-tree when opening a directory (e.g. `nvim .` or `:e dir`),
    -- then hand off to its own directory hijacker.
    vim.api.nvim_create_autocmd("BufEnter", {
      group = vim.api.nvim_create_augroup("plugins.nvim_tree.dir", { clear = true }),
      nested = true,
      callback = function(args)
        local path = vim.api.nvim_buf_get_name(args.buf)
        if path == "" or vim.fn.isdirectory(path) ~= 1 then
          return
        end
        pcall(vim.api.nvim_del_augroup_by_name, "plugins.nvim_tree.dir")
        require("lazy").load({ plugins = { "nvim-tree.lua" } })
        require("nvim-tree.actions.tree.open").open_on_directory(path)
      end,
    })
  end,
  opts = {
    view = { width = 30, side = "left" },
    filters = { dotfiles = false },
    sort = { sorter = "case_sensitive" },
    renderer = {
      group_empty = false, -- L toggles it
      icons = { show = { file = true, folder = true, folder_arrow = true, git = false } },
    },
    git = { enable = false },
    filesystem_watchers = { enable = false },
    sync_root_with_cwd = false,
    respect_buf_cwd = false,
    on_attach = function(bufnr)
      local api = require("nvim-tree.api")
      api.config.mappings.default_on_attach(bufnr)
      vim.keymap.set("n", "-", guarded_dir_up, { buffer = bufnr, nowait = true, desc = "nvim-tree: Up" })
    end,
  },
  keys = {
    {
      "<leader>e",
      function()
        local file = vim.api.nvim_buf_get_name(0)
        local dir = (file ~= "" and vim.bo.buftype == "") and vim.fs.dirname(file) or vim.fn.getcwd()
        require("nvim-tree.api").tree.toggle({ path = dir, find_file = true, focus = true })
      end,
      desc = "Toggle file explorer",
    },
  },
}
