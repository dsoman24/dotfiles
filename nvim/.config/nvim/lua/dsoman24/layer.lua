--- Personal development layer: language servers and style conventions
--- Path: lua/dsoman24/layer.lua

-- Server -> executable it needs. nvim-lspconfig supplies each default config;
-- a server is enabled only when its executable is on PATH, so the layer is
-- safe on machines that lack some of them.
local servers = {
  lua_ls = "lua-language-server", -- brew install lua-language-server
  basedpyright = "basedpyright-langserver", -- brew install basedpyright
  ruff = "ruff", -- brew install ruff (Python formatting; see dsoman24.style)
  jdtls = "jdtls", -- brew install jdtls (needs a JDK 21+)
  clangd = "clangd", -- Xcode command line tools, or brew install llvm
  texlab = "texlab", -- brew install texlab
}

local style = require("dsoman24.style")

-- Overrides on top of nvim-lspconfig's defaults; formatter conventions from
-- dsoman24.style are merged over these.
local settings = {
  lua_ls = {
    settings = {
      Lua = {
        -- Neovim's runtime: LuaJIT, the vim API, and the Snacks global.
        runtime = { version = "LuaJIT" },
        diagnostics = { globals = { "vim", "Snacks" } },
        workspace = { library = { vim.env.VIMRUNTIME }, checkThirdParty = false },
      },
    },
  },
  texlab = require("dsoman24.tex").texlab,
}

return {
  plugins = "dsoman24.plugins",
  setup = function()
    local registry = require("core.registry")
    local prefixes = registry.get("reload_prefixes")
    if prefixes then
      if not vim.tbl_contains(prefixes, "^dsoman24%.") then
        table.insert(prefixes, "^dsoman24%.")
      end
    else
      registry.provide("reload_prefixes", { "^dsoman24%." })
    end
    require("dsoman24.tex").setup()
    style.setup(servers)
    registry.on("lsp.setup", function()
      for name, exe in pairs(servers) do
        if vim.fn.executable(exe) == 1 then
          local config = vim.tbl_deep_extend(
            "force",
            settings[name] or {},
            style.servers[name] or {}
          )
          vim.lsp.config(name, config)
          vim.lsp.enable(name)
        end
      end
    end)
  end,
}
