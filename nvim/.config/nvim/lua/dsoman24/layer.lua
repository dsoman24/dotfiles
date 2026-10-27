--- Personal development layer: language servers
--- Path: lua/dsoman24/layer.lua

-- Server -> executable it needs. nvim-lspconfig supplies each default config;
-- a server is enabled only when its executable is on PATH, so the layer is
-- safe on machines that lack some of them.
local servers = {
  lua_ls = "lua-language-server", -- brew install lua-language-server
  basedpyright = "basedpyright-langserver", -- brew install basedpyright
  jdtls = "jdtls", -- brew install jdtls (needs a JDK 21+)
  clangd = "clangd", -- Xcode command line tools, or brew install llvm
  texlab = "texlab", -- brew install texlab
}

-- Overrides on top of nvim-lspconfig's defaults.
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
    require("dsoman24.tex").setup()
    require("core.registry").on("lsp.setup", function()
      for name, exe in pairs(servers) do
        if vim.fn.executable(exe) == 1 then
          if settings[name] then
            vim.lsp.config(name, settings[name])
          end
          vim.lsp.enable(name)
        end
      end
    end)
  end,
}
