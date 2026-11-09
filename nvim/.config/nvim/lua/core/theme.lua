--- Light/dark background that follows the terminal
--- Path: lua/core/theme.lua

-- The terminal's colors are the source of truth; the `theme` script
-- (alacritty/.local/bin/theme) switches Alacritty's. 'background' follows:
--   - where `theme` ran (the machine running Alacritty), the state file it
--     writes (~/.local/state/theme): read at startup and watched, so running
--     instances switch at once. It wins over the terminal, as tmux may still
--     report the old color;
--   - elsewhere (over ssh, no state file), the terminal's background color
--     (OSC 11), asked on start, on FocusGained and on :ThemeSync. Inside
--     tmux the question goes through to the outer terminal (passthrough),
--     since tmux's own answer can be stale.
-- Setting 'background' reloads the colorscheme (solarized handles both).

local M = {}

local state_dir = (vim.env.XDG_STATE_HOME or (vim.env.HOME .. "/.local/state"))
local state_file = state_dir .. "/theme"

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

local QUERY = "\027]11;?\007"
-- tmux answers QUERY from its own copy of the outer terminal's colors, which
-- older tmux (3.6) doesn't refresh when the terminal switches theme. Wrapped
-- in a passthrough (needs allow-passthrough, see tmux core/options.conf) the
-- query reaches the outer terminal itself, and tmux hands its reply back to
-- this pane.
local PASSTHROUGH = "\027Ptmux;\027" .. QUERY .. "\027\\"
-- How long to wait for the passthrough reply (an ssh round trip) before
-- falling back to asking tmux.
local PASSTHROUGH_WAIT_MS = 500

local waiting = false

--- Match 'background' to the state file, or else ask the terminal for its
--- background color (the reply sets it). No reply (headless, or a terminal
--- that doesn't answer) changes nothing.
function M.sync()
  local name = read_state()
  if name then
    M.apply(bg_of(name))
  elseif #vim.api.nvim_list_uis() == 0 then
    return
  elseif vim.env.TMUX then
    -- Ask only the outer terminal, so a stale tmux answer can't flash first;
    -- ask tmux if passthrough is off and nothing comes back.
    waiting = true
    io.stdout:write(PASSTHROUGH)
    vim.defer_fn(function()
      if waiting then
        waiting = false
        io.stdout:write(QUERY)
      end
    end, PASSTHROUGH_WAIT_MS)
  else
    io.stdout:write(QUERY)
  end
end

-- Replies arrive as TermResponse (data.sequence on 0.11+, a string on 0.10).
vim.api.nvim_create_autocmd("TermResponse", {
  group = group,
  nested = true, -- let the colorscheme reload fire ColorScheme autocmds
  callback = function(args)
    local seq = type(args.data) == "table" and args.data.sequence or args.data
    local bg = type(seq) == "string" and parse_osc11(seq)
    if bg then
      waiting = false
      if not read_state() then
        M.apply(bg)
      end
    end
  end,
})

vim.api.nvim_create_autocmd({ "UIEnter", "FocusGained" }, {
  group = group,
  callback = M.sync,
})

vim.api.nvim_create_user_command("ThemeSync", M.sync, {
  desc = "Match 'background' to the terminal's background color",
})

-- Seed from the state file before any colorscheme loads (no dark flash on
-- a local start), then watch for `theme` rewriting it. The watcher lives in
-- a global so a config reload (<leader>rc) replaces it instead of adding one.
M.sync()
if _G.core_theme_watcher then
  _G.core_theme_watcher:close()
  _G.core_theme_watcher = nil
end
if vim.uv.fs_stat(state_dir) then
  local watcher = vim.uv.new_fs_event()
  if watcher then
    watcher:start(state_dir, {}, function(_, file)
      if file == "theme" then
        vim.schedule(M.sync)
      end
    end)
    _G.core_theme_watcher = watcher
  end
end

return M
