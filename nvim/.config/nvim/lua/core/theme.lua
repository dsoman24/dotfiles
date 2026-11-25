--- Light/dark background that follows the terminal
--- Path: lua/core/theme.lua

-- The terminal's colors are the source of truth; the `theme` script
-- (alacritty/.local/bin/theme) switches Alacritty's. 'background' follows:
--   - where `theme` ran (the machine running Alacritty), the state file it
--     writes (~/.local/state/theme): read at startup and watched, so running
--     instances switch at once. It wins over the terminal, as tmux may still
--     report the old color;
--   - elsewhere inside tmux (over ssh), tmux's #{client_theme}. Alacritty's
--     Cmd+Shift+T types a theme report that sets it, and tmux's hook then
--     writes ~/.local/state/tmux-theme, which is watched (tmux
--     core/theme.conf). tmux's answer to OSC 11 below misses switches;
--   - otherwise (no report yet, or no tmux), the terminal's background color
--     (OSC 11).
-- All asked on start, on FocusGained and on :ThemeSync.
-- Setting 'background' reloads the colorscheme (solarized handles both).

local M = {}

local state_dir = (vim.env.XDG_STATE_HOME and vim.env.XDG_STATE_HOME ~= "") and vim.env.XDG_STATE_HOME
  or ((vim.env.HOME or vim.fn.expand("~")) .. "/.local/state")
local state_file = state_dir .. "/theme"
-- Pinged by tmux's client-*-theme hooks (tmux scripts/theme_ping.sh).
local tmux_ping = "tmux-theme"

local group = vim.api.nvim_create_augroup("core.theme", { clear = true })

--- Set 'background' to "light" or "dark" if it differs.
function M.apply(bg)
  if bg ~= vim.o.background then
    vim.o.background = bg
  end
end

-- Theme name from the state file, or nil when there is none.
local function read_state()
  local f = io.open(state_file)
  if not f then
    return nil
  end
  local name = f:read("l")
  f:close()
  return name and vim.trim(name) ~= "" and vim.trim(name) or nil
end

local function bg_of(name)
  return name:match("light$") and "light" or "dark"
end

-- The theme tmux last got reported by the terminal (#{client_theme}), or nil
-- outside tmux, before any report, or when tmux can't be asked.
local function parse_tmux_theme(res)
  if not res or res.code ~= 0 then
    return nil
  end
  local theme = vim.trim(res.stdout or "")
  return (theme == "light" or theme == "dark") and theme or nil
end

local function tmux_theme_sync()
  if not vim.env.TMUX or vim.env.TMUX == "" then
    return nil
  end
  local ok, res = pcall(function()
    return vim
      .system({ "tmux", "display-message", "-p", "#{client_theme}" }, { text = true })
      :wait(1000)
  end)
  return ok and parse_tmux_theme(res) or nil
end

local function tmux_theme_async(cb)
  if not vim.env.TMUX or vim.env.TMUX == "" then
    cb(nil)
    return
  end
  local ok = pcall(
    vim.system,
    { "tmux", "display-message", "-p", "#{client_theme}" },
    { text = true },
    function(res)
      local theme = parse_tmux_theme(res)
      vim.schedule(function()
        cb(theme)
      end)
    end
  )
  if not ok then
    cb(nil)
  end
end

-- One OSC 11 color component (1-4 hex digits) as 0..1.
local function component(hex)
  return tonumber(hex, 16) / (16 ^ #hex - 1)
end

-- "light"/"dark" from an OSC 11 reply (rgb: or rgba:), or nil.
local function parse_osc11(seq)
  local r, g, b = seq:match("^\027%]11;rgba?:(%x%x?%x?%x?)/(%x%x?%x?%x?)/(%x%x?%x?%x?)")
  if not r then
    return nil
  end
  local luminance = 0.299 * component(r)
    + 0.587 * component(g)
    + 0.114 * component(b)
  return luminance < 0.5 and "dark" or "light"
end

local function query_osc11()
  if #vim.api.nvim_list_uis() > 0 then
    io.stdout:write("\027]11;?\007")
    io.stdout:flush()
  end
end

-- Synchronous seed once at startup before any colorscheme loads (no dark flash).
local function sync_initial()
  local name = read_state()
  if name then
    M.apply(bg_of(name))
    return
  end
  local theme = tmux_theme_sync()
  if theme then
    M.apply(theme)
  elseif #vim.api.nvim_list_uis() > 0 then
    query_osc11()
  else
    vim.api.nvim_create_autocmd("UIEnter", {
      group = group,
      once = true,
      callback = query_osc11,
    })
  end
end

--- Match 'background' to the state file, else tmux's reported theme (async so
--- pane focus switches never stall the UI), else ask the terminal via OSC 11.
function M.sync()
  local name = read_state()
  if name then
    M.apply(bg_of(name))
    return
  end
  tmux_theme_async(function(theme)
    if theme then
      M.apply(theme)
    else
      query_osc11()
    end
  end)
end

local function start_ui_theme()
  -- Replies arrive as TermResponse (data.sequence on 0.11+, a string on 0.10).
  vim.api.nvim_create_autocmd("TermResponse", {
    group = group,
    nested = true, -- let the colorscheme reload fire ColorScheme autocmds
    callback = function(args)
      local seq = type(args.data) == "table" and args.data.sequence or args.data
      local bg = type(seq) == "string" and parse_osc11(seq)
      -- A reported theme wins: tmux's OSC 11 answer may predate it.
      if bg and not read_state() then
        tmux_theme_async(function(theme)
          if not theme and not read_state() then
            M.apply(bg)
          end
        end)
      end
    end,
  })

  vim.api.nvim_create_autocmd("FocusGained", {
    group = group,
    nested = true, -- a switch fires OptionSet/ColorScheme (lualine recolours)
    callback = M.sync,
  })

  sync_initial()
  -- nvim's own detection (vim/_defaults.lua) also sets 'background' from OSC 11
  -- replies, and its TUI asks again when tmux relays a theme report. Inside tmux
  -- that answer is stale and would undo a switch, so this module decides alone:
  -- marking the option as set (if the seed above didn't) makes nvim drop its
  -- handler at VimEnter by itself. Its startup reply is then read above.
  if not vim.api.nvim_get_option_info2("background", {}).was_set then
    vim.o.background = vim.o.background
  end
  pcall(vim.fn.mkdir, state_dir, "p")
  if vim.uv.fs_stat(state_dir) then
    local watcher = vim.uv.new_fs_event()
    if watcher then
      local pending = false
      watcher:start(state_dir, {}, function(_, file)
        if (file == "theme" or file == tmux_ping) and not pending then
          pending = true
          vim.defer_fn(function()
            pending = false
            M.sync()
          end, 25)
        end
      end)
      _G.core_theme_watcher = watcher
    end
  end
end

vim.api.nvim_create_user_command("ThemeSync", M.sync, {
  desc = "Match 'background' to the terminal's background color",
})

if _G.core_theme_watcher then
  if not _G.core_theme_watcher:is_closing() then
    _G.core_theme_watcher:close()
  end
  _G.core_theme_watcher = nil
end

if not vim.tbl_contains(vim.v.argv, "--headless") then
  start_ui_theme()
end

return M
