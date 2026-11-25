--- Generic path display helpers
--- Path: lua/core/path.lua

local registry = require("core.registry")

local M = {}

--- Path relative to home (~/...).
function M.home_relative(path)
  return vim.fn.fnamemodify(path, ":~")
end

-- Generic display: ~-relative, "[No Name]" for unnamed buffers. Pure string
-- work, no stat calls.
local function default_display(path)
  if path == nil or path == "" then
    return "[No Name]"
  end
  return M.home_relative(path)
end

--- How a path is shown in the statusline: the `path.display` provider when a
--- layer supplies one, else the generic display.
function M.display(path)
  return registry.call("path.display", default_display, path) or default_display(path)
end

--- Display name for a buffer (0 = current).
function M.buf_display(buf)
  return M.display(vim.api.nvim_buf_get_name(buf or 0))
end

-- directory -> { root, kind } or false. Looked up once per directory, so
-- statusline redraws and new buffers in a known directory never stat.
local vcs_cache = {}

--- Version control for a path: { root = <dir>, kind = "jj" | "git" }, or nil.
--- Stops at the nearest repo marker walking upward; jj wins over git in the
--- same directory (colocated repos), matching tmux's status_vcs.sh.
function M.vcs(path)
  local dir
  if path and path ~= "" then
    local abs = vim.fs.normalize(vim.fn.fnamemodify(path, ":p"))
    if vim.fn.isdirectory(abs) == 1 then
      dir = abs:gsub("/+$", "")
      if dir == "" then
        dir = "/"
      end
    else
      dir = vim.fs.dirname(abs)
    end
  else
    dir = vim.fs.normalize(vim.fn.getcwd())
  end
  local hit = vcs_cache[dir]
  if hit == nil then
    local cur = dir
    local found = false
    while cur and cur ~= "" do
      local jj_stat = vim.uv.fs_stat(cur .. "/.jj")
      if jj_stat and jj_stat.type == "directory" then
        found = { root = cur, kind = "jj" }
        break
      end
      if vim.uv.fs_stat(cur .. "/.git") then
        found = { root = cur, kind = "git" }
        break
      end
      local parent = vim.fs.dirname(cur)
      if not parent or parent == cur then
        break
      end
      cur = parent
    end
    hit = found
    vcs_cache[dir] = hit
  end
  return hit or nil
end

--- Workspace (repo) root from the `workspace_root` provider, or nil.
function M.workspace_root(path)
  return registry.call("workspace_root", nil, path)
end

return M
