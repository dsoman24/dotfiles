--- General keymaps
--- Path: lua/core/keymaps.lua

local map = vim.keymap.set

-- Reload in place: forget core modules plus every namespace layers declared
-- through `reload_prefixes`, then re-source init.lua. Prefixes are read
-- before core.registry itself is forgotten.
local function reload_config()
  local patterns = { "^core%." }
  for _, name in ipairs(require("core.layers").names()) do
    table.insert(patterns, "^" .. vim.pesc(name) .. "%.")
  end
  vim.list_extend(patterns, require("core.registry").get("reload_prefixes", {}))
  for name in pairs(package.loaded) do
    for _, pattern in ipairs(patterns) do
      if name:match(pattern) then
        package.loaded[name] = nil
        break
      end
    end
  end
  local rc = (vim.env.MYVIMRC and vim.env.MYVIMRC ~= "") and vim.env.MYVIMRC
    or (vim.fn.stdpath("config") .. "/init.lua")
  dofile(rc)
  vim.notify("Configuration reloaded!")
end

map("n", "<leader>rc", reload_config, { desc = "Reload configuration" })

-- Search and view
map("n", "<leader>nh", "<cmd>nohlsearch<cr>", { desc = "Clear search highlight" })
map("n", "<leader>th", function()
  vim.o.hlsearch = not vim.o.hlsearch
end, { desc = "Toggle search highlighting" })
map("n", "<leader>tr", function()
  vim.wo.relativenumber = not vim.wo.relativenumber
end, { desc = "Toggle relative numbers" })

-- Clipboard: gy is "+y, so it composes like y (gyiw, gy$, gyy for the line,
-- since the second y completes the operator). No gyy mapping: it would make
-- gy a strict prefix.
map({ "n", "x" }, "gy", '"+y', { desc = "Yank to system clipboard" })

-- Absolute path of the current buffer's file, into both the unnamed register
-- (for p) and the system clipboard.
map("n", "<leader>yp", function()
  local path = vim.api.nvim_buf_get_name(0)
  if path == "" then
    vim.notify("Buffer has no file", vim.log.levels.WARN)
    return
  end
  path = vim.fn.fnamemodify(path, ":p")
  vim.fn.setreg('"', path)
  vim.fn.setreg("+", path)
  vim.notify("Yanked " .. path)
end, { desc = "Yank absolute file path" })

-- Splits
map("n", "<leader>|", "<cmd>vsplit<cr>", { desc = "Split vertically" })
map("n", "<leader>-", "<cmd>split<cr>", { desc = "Split horizontally" })
map("n", "<S-Left>", "<C-w>h", { desc = "Focus split left" })
map("n", "<S-Down>", "<C-w>j", { desc = "Focus split below" })
map("n", "<S-Up>", "<C-w>k", { desc = "Focus split above" })
map("n", "<S-Right>", "<C-w>l", { desc = "Focus split right" })

-- Move the divider next to the current window 5 cells in the key's direction,
-- whichever side of it the window is on. The right/lower divider wins when
-- there are neighbours on both sides.
local function move_divider(dir)
  local horizontal = dir == "h" or dir == "l"
  local after = horizontal and "l" or "j" -- neighbour right/below
  local before = horizontal and "h" or "k"
  local toward_after = dir == "l" or dir == "j"
  local delta
  if vim.fn.winnr(after) ~= vim.fn.winnr() then
    delta = toward_after and 5 or -5 -- divider after us: grow toward it
  elseif vim.fn.winnr(before) ~= vim.fn.winnr() then
    delta = toward_after and -5 or 5 -- divider before us: shrink away
  else
    return
  end
  local cmd = horizontal and "vertical resize" or "resize"
  vim.cmd(("%s %+d"):format(cmd, delta))
end
for key, name in pairs({ h = "left", j = "down", k = "up", l = "right" }) do
  map("n", "<M-" .. key .. ">", function()
    move_divider(key)
  end, { desc = "Move divider " .. name })
end

-- Buffers. <Tab> is the same byte as <C-i> in a terminal, so mapping it gives
-- up jump-forward; <C-o> still jumps back. Tab order is bufferline's when it
-- is loaded, else buffer-number order.
local function cycle(step)
  local cmd = step > 0 and "BufferLineCycleNext" or "BufferLineCyclePrev"
  if vim.fn.exists(":" .. cmd) == 2 then
    vim.cmd(cmd)
  else
    vim.cmd(step > 0 and "bnext" or "bprevious")
  end
end
map("n", "<Tab>", function()
  cycle(1)
end, { desc = "Next buffer" })
map("n", "<S-Tab>", function()
  cycle(-1)
end, { desc = "Previous buffer" })

-- Close the buffer but keep the window: confirm unsaved edits before
-- switching away, and show another listed buffer (or an empty one) first.
map("n", "<leader>bd", function()
  local buf = vim.api.nvim_get_current_buf()
  if not vim.bo[buf].buflisted then
    return
  end
  local force = false
  if vim.bo[buf].modified then
    local name = vim.api.nvim_buf_get_name(buf)
    local label = name ~= "" and vim.fn.fnamemodify(name, ":~:.") or "[No Name]"
    local choice = vim.fn.confirm(("Save changes to %q?"):format(label), "&Yes\n&No\n&Cancel", 3)
    if choice == 1 then
      local ok, err = pcall(vim.cmd.write)
      if not ok then
        vim.notify(tostring(err), vim.log.levels.ERROR)
        return
      end
      if vim.bo[buf].modified then
        return
      end
    elseif choice == 2 then
      force = true
      -- Clear modified before switching away so BufLeave autosave does not
      -- write the explicitly discarded edits to disk.
      vim.bo[buf].modified = false
    else
      return
    end
  end
  local others = vim.tbl_filter(function(b)
    return b ~= buf and vim.bo[b].buflisted
  end, vim.api.nvim_list_bufs())
  if #others > 0 then
    cycle(-1)
  else
    vim.cmd.enew()
  end
  if vim.api.nvim_buf_is_valid(buf) then
    vim.cmd((force and "bdelete! " or "bdelete ") .. buf)
  end
end, { desc = "Close buffer" })
