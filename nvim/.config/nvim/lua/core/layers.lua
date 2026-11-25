--- Optional site layer discovery and loading
--- Path: lua/core/layers.lua

-- A layer is lua/<name>/layer.lua returning a table:
--   enabled   function (or boolean) deciding whether this machine qualifies
--   setup     function run before plugins load
--   plugins   lazy.nvim import path for the layer's own spec directory
--   lockfile  true to keep lua/<name>/lazy-lock.json while enabled
-- Core never names a layer; it only discovers them here.
--
-- Opt-out: layers named in $NVIM_DISABLE_LAYERS (space/comma separated) are
-- skipped without being loaded, e.g. to keep a personal layer off at work.

local M = {}

local active = {} -- { name = string, spec = table }, alphabetical

local function fail(name, err)
  vim.notify(("layers: '%s' failed: %s"):format(name, err), vim.log.levels.ERROR)
end

local function disabled()
  local set = {}
  for name in (vim.env.NVIM_DISABLE_LAYERS or ""):gmatch("[^%s,]+") do
    set[name] = true
  end
  return set
end

-- Only lua/ under the config root is scanned: one small directory listing.
local function discover()
  local root = vim.fn.stdpath("config") .. "/lua"
  local skip = disabled()
  local names = {}
  for name, kind in vim.fs.dir(root) do
    if name:sub(1, 1) ~= "." and not skip[name] and (kind == "directory" or kind == "link") then
      local st = vim.uv.fs_stat(root .. "/" .. name .. "/layer.lua")
      if st and st.type == "file" then
        table.insert(names, name)
      end
    end
  end
  table.sort(names)
  return names
end

--- Load, check and set up every layer, alphabetically. A layer that errors
--- is reported once and skipped.
function M.load()
  active = {}
  for _, name in ipairs(discover()) do
    local ok, result = pcall(function()
      local spec = require(name .. ".layer")
      if type(spec) ~= "table" then
        error("layer.lua must return a table")
      end
      local enabled = spec.enabled
      if type(enabled) == "function" then
        enabled = enabled()
      end
      -- No `enabled` field means always enabled.
      if spec.enabled ~= nil and not enabled then
        return nil
      end
      if spec.setup then
        spec.setup()
      end
      return spec
    end)
    if not ok then
      fail(name, result)
    elseif result then
      table.insert(active, { name = name, spec = result })
    end
  end
end

--- Names of the active layers.
function M.names()
  return vim.tbl_map(function(layer)
    return layer.name
  end, active)
end

--- lazy.nvim imports for the active layers' spec directories.
function M.imports()
  local imports = {}
  for _, layer in ipairs(active) do
    if layer.spec.plugins then
      table.insert(imports, { import = layer.spec.plugins })
    end
  end
  return imports
end

--- Lockfile path of the alphabetically last active layer that owns one, or
--- nil for lazy.nvim's default.
function M.lockfile()
  local path
  for _, layer in ipairs(active) do
    if layer.spec.lockfile then
      path = vim.fn.stdpath("config") .. "/lua/" .. layer.name .. "/lazy-lock.json"
    end
  end
  return path
end

return M
