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
--- jj wins over git when both apply (colocated repos), as in the tmux config.
function M.vcs(path)
  local dir = (path and path ~= "") and vim.fs.dirname(path) or vim.fn.getcwd()
  local hit = vcs_cache[dir]
  if hit == nil then
    local jj = vim.fs.root(dir, ".jj")
    local git = not jj and vim.fs.root(dir, ".git")
    hit = (jj and { root = jj, kind = "jj" }) or (git and { root = git, kind = "git" }) or false
    vcs_cache[dir] = hit
  end
  return hit or nil
end

--- Workspace (repo) root from the `workspace_root` provider, or nil.
function M.workspace_root(path)
  return registry.call("workspace_root", nil, path)
end

return M
