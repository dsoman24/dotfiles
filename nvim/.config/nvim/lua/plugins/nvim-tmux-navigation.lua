local function nav(dir)
  return function()
    require("nvim-tmux-navigation")["NvimTmuxNavigate" .. dir]()
  end
end

-- Tell tmux this pane's C-h/j/k/l belong to nvim: while nvim runs in the
-- foreground, the pane option @is_vim holds its pid, and tmux's bindings
-- (tmux core/navigation.conf) hand the keys over instead of moving panes.
-- Cleared on suspend and exit; a watcher clears it if nvim dies without
-- running its autocmds (SIGKILL, crash). A clear only removes this nvim's own
-- pid, so a newer nvim in the same pane keeps its flag.
local function flag_pane()
  local pane = vim.env.TMUX and vim.env.TMUX_PANE
  -- Nested in another nvim's :terminal ($NVIM): the outer nvim owns the flag.
  if not pane or vim.env.NVIM then
    return
  end
  local pid = tostring(vim.fn.getpid())
  local quiet = { stdout = false, stderr = false }
  -- tmux command that unsets @is_vim only while it still holds our pid.
  local unset = { "if", "-F", "-t", pane, "#{==:#{@is_vim}," .. pid .. "}", "set -pu -t " .. pane .. " @is_vim" }

  local function on()
    if vim.fn.executable("tmux") == 1 then
      pcall(vim.system, { "tmux", "set", "-p", "-t", pane, "@is_vim", pid }, quiet)
    end
  end
  -- Waits: the flag must be gone before the shell gets the terminal back.
  local function off()
    if vim.fn.executable("tmux") == 1 then
      local ok, obj = pcall(vim.system, vim.list_extend({ "tmux" }, unset), quiet)
      if ok and obj then
        obj:wait()
      end
    end
  end

  local group = vim.api.nvim_create_augroup("tmux_is_vim", { clear = true })
  vim.api.nvim_create_autocmd("VimEnter", {
    group = group,
    callback = function()
      -- Headless (scripts, plugin jobs): nobody is pressing keys, so don't
      -- arm the flag, watcher, or suspend/exit hooks.
      if #vim.api.nvim_list_uis() == 0 or vim.fn.executable("tmux") == 0 then
        return
      end
      on()
      -- Watcher: blocks reading a pipe only nvim holds. The kernel closes it
      -- when nvim exits for any reason, so read returns and the flag goes.
      -- detach: nvim leaves it running on exit.
      pcall(
        vim.system,
        { "sh", "-c", 'read _; exec tmux "$@"', "sh", unpack(unset) },
        { stdin = true, stdout = false, stderr = false, detach = true }
      )
      vim.api.nvim_create_autocmd("VimResume", { group = group, callback = on })
      vim.api.nvim_create_autocmd({ "VimSuspend", "VimLeavePre" }, { group = group, callback = off })
    end,
  })
end

return {
  "alexghergh/nvim-tmux-navigation",
  -- Runs at startup even though the plugin loads on its first key.
  init = flag_pane,
  -- At the editor edge the keys continue into the neighbouring tmux pane;
  -- when the tmux pane is zoomed they stay inside the editor.
  opts = { disable_when_zoomed = true },
  keys = {
    { "<C-h>", nav("Left"), desc = "Focus split/pane left" },
    { "<C-j>", nav("Down"), desc = "Focus split/pane below" },
    { "<C-k>", nav("Up"), desc = "Focus split/pane above" },
    { "<C-l>", nav("Right"), desc = "Focus split/pane right" },
  },
}
