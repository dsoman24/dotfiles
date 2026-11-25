local function telescope(picker, opts)
  return function()
    require("telescope.builtin")[picker](opts and opts() or nil)
  end
end

local function recent_files()
  require("telescope").extensions.recent_files.pick()
end

-- The tmux config is stowed into ~/.config/tmux; resolving the link opens it
-- in the dotfiles checkout.
local function tmux_config()
  local xdg = (vim.env.XDG_CONFIG_HOME and vim.env.XDG_CONFIG_HOME ~= "") and vim.env.XDG_CONFIG_HOME
    or "~/.config"
  local dir = vim.fn.resolve(vim.fn.expand(xdg .. "/tmux"))
  require("telescope.builtin").find_files({ cwd = dir, hidden = true, follow = true, prompt_title =
  "tmux config" })
end

-- Legacy bridge: the session layer publishes _G.restore_current_workspace_session.
local function restore_session()
  if _G.restore_current_workspace_session then
    _G.restore_current_workspace_session()
  else
    vim.notify("No session support loaded", vim.log.levels.WARN)
  end
end

return {
  "folke/snacks.nvim",
  -- Dashboard, notifier and input must exist before the first screen.
  lazy = false,
  priority = 1000,
  opts = function()
    local big = require("core.options")
    return {
      dashboard = {
        preset = {
          keys = {
            { icon = "\u{f002} ", key = "f", desc = "find file",    action = telescope("find_files") },
            { icon = "\u{f15b} ", key = "n", desc = "new file",     action = ":ene | startinsert" },
            { icon = "\u{f022} ", key = "g", desc = "find text",    action = telescope("live_grep") },
            { icon = "\u{f0c5} ", key = "r", desc = "recent files", action = recent_files },
            {
              icon = "\u{f423} ",
              key = "c",
              desc = "config",
              action = telescope("find_files", function()
                return { cwd = vim.fn.stdpath("config"), follow = true }
              end),
            },
            { icon = "\u{f489} ", key = "t", desc = "tmux config",     action = tmux_config },
            { icon = "\u{e348} ", key = "s", desc = "restore session", action = restore_session },
            {
              icon = "\u{f04b2} ",
              key = "L",
              desc = "lazy",
              action = ":Lazy",
              enabled = package.loaded.lazy ~= nil,
            },
            { icon = "\u{f426} ", key = "q", desc = "quit", action = ":qa" },
          },
        },
      },
      input = { enabled = true },
      notifier = { enabled = true },
      picker = { enabled = true },
      -- Same threshold as core; core already announces big-file mode, and
      -- only file size counts (no long-line heuristic), so it stays consistent.
      bigfile = {
        enabled = true,
        notify = false,
        size = big.bigfile_size,
        line_length = math.huge,
      },
    }
  end,
  keys = {
    {
      "<leader>ss",
      function()
        Snacks.picker.lsp_symbols()
      end,
      desc = "LSP symbols (buffer)",
    },
  },
}
