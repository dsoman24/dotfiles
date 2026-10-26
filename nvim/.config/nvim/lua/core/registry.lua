--- Capability registry: named providers and hooks
--- Path: lua/core/registry.lua

-- Layers provide capabilities and listen on hooks; core reads them at use
-- time (inside callbacks), so load order never matters.
--
-- Core capabilities (all optional):
--   path.display     fn(path) -> string, how a path is shown in the statusline
--   reload_prefixes  list of Lua patterns for module namespaces to forget on reload
--   workspace_root   fn(path?) -> root or nil
--   lsp.setup (hook) receives { on_attach, capabilities }
--
-- Legacy globals, kept only as bridges (everything else goes through here):
--   _G.get_scoped_dirs                    search scopes -> pickers
--   _G.restore_current_workspace_session  sessions -> dashboard

local M = {}

local providers = {}
local hooks = {}

--- Provide a capability. Providing a name twice warns; the later value wins.
function M.provide(name, value)
  if providers[name] ~= nil then
    vim.notify(("registry: '%s' provided twice"):format(name), vim.log.levels.WARN)
  end
  providers[name] = value
end

--- The provided value, or `default` when nothing provides `name`.
function M.get(name, default)
  local value = providers[name]
  if value == nil then
    return default
  end
  return value
end

--- Call the provided function with the arguments; a provided non-function is
--- returned as is. Falls back to `default` (called if it is a function).
function M.call(name, default, ...)
  local value = M.get(name, default)
  if type(value) == "function" then
    return value(...)
  end
  return value
end

--- Listen on a hook. Listeners run in registration order.
function M.on(hook, fn)
  hooks[hook] = hooks[hook] or {}
  table.insert(hooks[hook], fn)
end

--- Run every listener of a hook; a failing listener reports an error and
--- does not stop the others.
function M.run(hook, ...)
  for i, fn in ipairs(hooks[hook] or {}) do
    local ok, err = pcall(fn, ...)
    if not ok then
      vim.notify(("registry: hook '%s' listener %d failed: %s"):format(hook, i, err), vim.log.levels.ERROR)
    end
  end
end

--- Provider names and hooks with listener counts, for debugging.
function M.dump()
  local names = vim.tbl_keys(providers)
  table.sort(names)
  local counts = {}
  for hook, list in pairs(hooks) do
    counts[hook] = #list
  end
  return { providers = names, hooks = counts }
end

return M
