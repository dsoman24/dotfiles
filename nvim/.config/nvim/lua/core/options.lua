--- Options, diagnostics, autocmds
--- Path: lua/core/options.lua

local M = {}

-- One big-file threshold for everything (core, treesitter, minimap, autosave).
M.bigfile_size = 500 * 1024

--- True when the buffer was opened in big-file mode.
function M.is_big(buf)
  return vim.b[buf or 0].bigfile == true
end

-- Leader first, before any mapping is defined.
vim.g.mapleader = " "
vim.g.maplocalleader = " "

local o = vim.opt

-- Window
o.number = true
o.relativenumber = true
o.signcolumn = "yes" -- always present, so text never shifts
o.colorcolumn = "80"
o.cursorline = true
o.wrap = false
o.scrolloff = 8
o.sidescrolloff = 8
o.termguicolors = true
o.showmode = false -- the statusline shows the mode
o.mouse = "a"
o.winborder = "rounded" -- every floating window
o.splitright = true
o.splitbelow = true
o.laststatus = 3 -- one global statusline; per-window info is in the winbar

-- Typing and searching
o.tabstop = 2
o.shiftwidth = 2
o.softtabstop = 2
o.expandtab = true
-- Indent from filetype plugins only; smartindent would un-indent lines
-- starting with # (Python/shell comments, C preprocessor).
o.smartindent = false
o.cindent = false
o.ignorecase = true
o.smartcase = true
o.hlsearch = true
-- Clipboard stays out of d/c/x/s; only gy (keymaps) writes the + register.
o.clipboard = ""
o.inccommand = "split" -- live :s/:g preview with off-screen matches in a split
o.confirm = true
o.timeoutlen = 400
o.updatetime = 400 -- CursorHold ("hover") after 400ms

-- Files
-- Undo lives under stdpath("state") (local disk by default). A layer whose
-- home is on a network filesystem overrides undodir in its setup.
o.undofile = true
o.autoread = true
o.diffopt = "internal,filler,closeoff,algorithm:histogram,indent-heuristic,linematch:60"

local group = vim.api.nvim_create_augroup("core.options", { clear = true })
local autocmd = vim.api.nvim_create_autocmd

local function real_file(buf)
  return vim.api.nvim_buf_is_valid(buf)
    and vim.bo[buf].buftype == ""
    and vim.api.nvim_buf_get_name(buf) ~= ""
end

-- Reload changed files for the buffer being entered only, never all buffers
-- and never on idle: on a network filesystem every check is a round trip.
autocmd({ "BufEnter", "FocusGained" }, {
  group = group,
  callback = function(args)
    if real_file(args.buf) and vim.fn.mode() ~= "c" then
      vim.cmd.checktime(args.buf)
    end
  end,
})

-- Autosave: write modified real files 1s after the last edit (outside insert
-- mode), and at once on BufLeave, FocusLost and suspend (<C-z>). Size comes
-- from the buffer in memory (no stat). vim.b.autosaving is set during the
-- write so on-save hooks (formatting, LaTeX builds) can skip it. A failed
-- write is reported, never swallowed.
local function autosave(buf)
  if not real_file(buf) or not vim.bo[buf].modified or vim.bo[buf].readonly or not vim.bo[buf].modifiable then
    return
  end
  if M.is_big(buf) or vim.api.nvim_buf_get_offset(buf, vim.api.nvim_buf_line_count(buf)) > M.bigfile_size then
    return
  end
  vim.b[buf].autosaving = true
  -- 'confirm' would turn a failure (e.g. a read-only file) into a dialog on
  -- every idle save; off for the write, so it raises and is reported instead.
  local confirm = vim.o.confirm
  vim.o.confirm = false
  local ok, err = pcall(vim.api.nvim_buf_call, buf, function()
    vim.cmd("silent lockmarks update")
  end)
  vim.o.confirm = confirm
  vim.b[buf].autosaving = nil
  if not ok then
    -- Just the Vim error (E505: ...), without the Lua traceback around it.
    err = tostring(err)
    err = err:match("(E%d+:.-)%s+stack traceback") or err:match("E%d+:.*") or err
    local name = vim.fn.fnamemodify(vim.api.nvim_buf_get_name(buf), ":~:.")
    vim.notify(("Autosave failed for %s: %s"):format(name, err), vim.log.levels.ERROR)
  end
end

local function autosave_all()
  for _, buf in ipairs(vim.api.nvim_list_bufs()) do
    if vim.api.nvim_buf_is_loaded(buf) then
      autosave(buf)
    end
  end
end

-- Idle save: one debounced timer, restarted by every edit and by leaving
-- insert mode. It never writes mid-insert (no half-typed words reaching file
-- watchers); InsertLeave restarts the countdown instead. Visual and normal
-- mode only, so a pending operator or the command line is never disturbed.
M.autosave_delay = 1000
if _G.core_idle_timer then
  _G.core_idle_timer:stop()
  if not _G.core_idle_timer:is_closing() then
    _G.core_idle_timer:close()
  end
end
local idle_timer = assert(vim.uv.new_timer())
_G.core_idle_timer = idle_timer
autocmd({ "TextChanged", "InsertLeave" }, {
  group = group,
  callback = function(args)
    local buf = args.buf
    idle_timer:stop()
    idle_timer:start(
      M.autosave_delay,
      0,
      vim.schedule_wrap(function()
        if vim.api.nvim_get_mode().mode:match("^[nvV\22]$") then
          autosave(buf)
        end
      end)
    )
  end,
})

autocmd("BufLeave", {
  group = group,
  callback = function(args)
    autosave(args.buf)
  end,
})
autocmd({ "FocusLost", "VimSuspend" }, {
  group = group,
  callback = autosave_all,
})

-- Diagnostics
local sev = vim.diagnostic.severity
vim.diagnostic.config({
  virtual_text = { prefix = "\u{25cf}", source = "if_many" },
  virtual_lines = false,
  severity_sort = true,
  underline = { severity = { min = sev.WARN } },
  update_in_insert = false,
  signs = {
    text = {
      [sev.ERROR] = "\u{f015a} ",
      [sev.WARN] = "\u{f002a} ",
      [sev.INFO] = "\u{f02fd} ",
      [sev.HINT] = "\u{f0336} ",
    },
  },
  float = { border = "rounded", source = "if_many" },
})

local diag_win

local function hover_blocked()
  if vim.api.nvim_win_get_config(0).relative ~= "" then
    return true
  end
  if diag_win and vim.api.nvim_win_is_valid(diag_win) then
    return true
  end
  -- Note: Neovim converts `relative = "cursor"` floats (including LSP K hover)
  -- into `relative = "win"` anchored to the current window with focusable=true,
  -- whereas ambient chrome floats (neominimap/notifier) are non-focusable or editor-relative.
  local cur_win = vim.api.nvim_get_current_win()
  for _, win in ipairs(vim.api.nvim_tabpage_list_wins(0)) do
    local cfg = vim.api.nvim_win_get_config(win)
    if cfg.relative == "cursor" or (cfg.relative == "win" and cfg.win == cur_win and cfg.focusable) then
      return true
    end
  end
  return false
end

-- Same-line text is cut at the 80-column guide, so a normal-mode hover shows
-- the full message under the cursor. Never focused, closes on move/typing,
-- never stacks on an active modal or cursor float (e.g. LSP K hover), while
-- ignoring ambient chrome floats like neominimap and notification toasts.
autocmd("CursorHold", {
  group = group,
  callback = function()
    if vim.fn.mode() ~= "n" or hover_blocked() then
      return
    end
    local _, win = vim.diagnostic.open_float({
      scope = "cursor",
      focusable = false,
      close_events = { "CursorMoved", "CursorMovedI", "InsertEnter", "BufLeave", "FocusLost" },
    })
    diag_win = win
  end,
})

-- Big files (> 500KB): decided once at read time from the file size.
autocmd("BufReadPre", {
  group = group,
  callback = function(args)
    if vim.fn.getfsize(args.match) <= M.bigfile_size then
      return
    end
    local bo = vim.bo[args.buf]
    vim.b[args.buf].bigfile = true
    vim.b[args.buf].minidiff_disable = true
    bo.swapfile = false
    bo.undofile = false
    bo.bufhidden = "unload"
    vim.notify(("Big file mode: %s"):format(vim.fn.fnamemodify(args.match, ":~:.")), vim.log.levels.WARN)
  end,
})

-- Per-window settings for big buffers, scoped to that buffer in the window.
autocmd("BufWinEnter", {
  group = group,
  callback = function(args)
    if not M.is_big(args.buf) then
      return
    end
    local wo = vim.wo[0][0]
    wo.foldmethod = "manual"
    wo.cursorline = false
    wo.relativenumber = false
  end,
})

-- Statusline and bracket matching are global, so toggle them on entering
-- and leaving a big buffer. Initialize from the current buffer so reloads
-- inside a big file keep laststatus and MatchParen in sync.
local big_active = M.is_big(0)
if big_active then
  vim.o.laststatus = 0
  pcall(vim.cmd, "NoMatchParen")
else
  pcall(vim.cmd, "DoMatchParen")
end
autocmd("BufEnter", {
  group = group,
  callback = function(args)
    if vim.bo[args.buf].buftype ~= "" then
      return
    end
    local big = M.is_big(args.buf)
    if big == big_active then
      return
    end
    big_active = big
    vim.o.laststatus = big and 0 or 3
    pcall(vim.cmd, big and "NoMatchParen" or "DoMatchParen")
  end,
})

return M
