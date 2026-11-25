--- Neovim entry point
--- Path: init.lua

-- Options and general keymaps first; leader must be set before any mapping.
require("core.options")
require("core.keymaps")
-- Light/dark from the terminal; before plugins so the colorscheme loads right.
require("core.theme")

-- Layer setup runs before lazy.nvim, so anything a layer registers is in
-- place before any plugin config reads it.
local layers = require("core.layers")
layers.load()

-- Bootstrap lazy.nvim (stable). Fail hard instead of limping on without it.
local lazypath = vim.fn.stdpath("data") .. "/lazy/lazy.nvim"
if not vim.uv.fs_stat(lazypath) then
  local out = vim.fn.system({
    "git",
    "clone",
    "--filter=blob:none",
    "--branch=stable",
    "https://github.com/folke/lazy.nvim.git",
    lazypath,
  })
  if vim.v.shell_error ~= 0 then
    vim.api.nvim_echo({
      { "failed to clone lazy.nvim:\n", "ErrorMsg" },
      { out, "WarningMsg" },
      { "\nPress any key to exit..." },
    }, true, {})
    vim.fn.getchar()
    os.exit(1)
  end
end
vim.opt.rtp:prepend(lazypath)

-- lazy.nvim refuses to be set up twice; on reload the plugin set stays as is.
if not vim.g.lazy_did_setup then
  local spec = { { import = "plugins" } }
  vim.list_extend(spec, layers.imports())
  require("lazy").setup({
    spec = spec,
    -- nil keeps lazy's default (the root lazy-lock.json).
    lockfile = layers.lockfile(),
    -- Use the real colorscheme even during a first-start install.
    install = { colorscheme = { "solarized" } },
    performance = {
      rtp = {
        disabled_plugins = { "gzip", "tarPlugin", "tohtml", "tutor", "zipPlugin" },
      },
    },
  })
else
  local lazy_cfg = package.loaded["lazy.core.config"]
  local lsp_plugin = lazy_cfg and lazy_cfg.plugins and lazy_cfg.plugins["nvim-lspconfig"]
  if lsp_plugin and lsp_plugin._ and lsp_plugin._.loaded then
    require("core.lsp").setup()
  end
end
