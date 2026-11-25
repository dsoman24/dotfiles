--- Generic LSP on_attach / setup
--- Path: lua/core/lsp.lua

-- Core configures no server of its own: layers add servers on the
-- `lsp.setup` hook. Everything here applies to any server that attaches.

local registry = require("core.registry")

local M = {}

--- Client capabilities, with completion capabilities from nvim-cmp.
function M.capabilities()
  local caps = vim.lsp.protocol.make_client_capabilities()
  local ok, cmp_lsp = pcall(require, "cmp_nvim_lsp")
  if ok then
    caps = vim.tbl_deep_extend("force", caps, cmp_lsp.default_capabilities())
  end
  return caps
end

local function supports(buf, method)
  for _, client in ipairs(vim.lsp.get_clients({ bufnr = buf })) do
    if client:supports_method(method, buf) then
      return true
    end
  end
  return false
end

-- A half-resolved merge must never be reflowed.
local function has_conflict_markers(buf)
  return vim.api.nvim_buf_call(buf, function()
    return vim.fn.search([[\v^(\<{7}|\>{7})( |$)]], "nw") > 0
  end)
end

--- Buffer-local LSP keymaps and autocmds. Idempotent, so it is safe when
--- several clients attach or a layer also passes it as on_attach.
function M.on_attach(_, buf)
  local function map(lhs, rhs, desc, mode)
    vim.keymap.set(mode or "n", lhs, rhs, { buffer = buf, desc = desc, nowait = true })
  end
  local b = vim.lsp.buf
  map("K", b.hover, "Hover")
  map("gd", b.definition, "Go to definition")
  map("gD", b.declaration, "Go to declaration")
  map("gi", b.implementation, "Go to implementation")
  map("gr", b.references, "References")
  map("gs", b.signature_help, "Signature help")
  map("gt", b.type_definition, "Go to type definition")
  map("g0", b.document_symbol, "Document symbols")
  map("gW", b.workspace_symbol, "Workspace symbols")
  map("<leader>rn", b.rename, "Rename")
  map("<leader>ca", b.code_action, "Code actions")
  map("<leader>cf", function()
    b.code_action({ apply = true })
  end, "Apply code action")
  map("[d", function()
    vim.diagnostic.jump({ count = -1, float = true })
  end, "Previous diagnostic")
  map("]d", function()
    vim.diagnostic.jump({ count = 1, float = true })
  end, "Next diagnostic")

  local group = vim.api.nvim_create_augroup("core.lsp." .. buf, { clear = true })

  -- Format on :w through the server (1s max). The autosave safety net sets
  -- vim.b.autosaving and is skipped, as are buffers with conflict markers.
  vim.api.nvim_create_autocmd("BufWritePre", {
    group = group,
    buffer = buf,
    callback = function()
      if vim.b[buf].autosaving or not supports(buf, "textDocument/formatting") then
        return
      end
      if has_conflict_markers(buf) then
        vim.notify("Conflict markers present; not formatting", vim.log.levels.WARN)
        return
      end
      vim.lsp.buf.format({
        bufnr = buf,
        timeout_ms = 1000,
        filter = function(client)
          return client:supports_method("textDocument/formatting", buf)
        end,
      })
    end,
  })

  -- Highlight other occurrences on hover (CursorHold); clear on move.
  vim.api.nvim_create_autocmd("CursorHold", {
    group = group,
    buffer = buf,
    callback = function()
      if supports(buf, "textDocument/documentHighlight") then
        vim.lsp.buf.document_highlight()
      end
    end,
  })
  vim.api.nvim_create_autocmd({ "CursorMoved", "InsertEnter", "BufLeave" }, {
    group = group,
    buffer = buf,
    callback = function()
      vim.lsp.buf.clear_references()
    end,
  })
end

--- Advertise capabilities to every server, wire on_attach through LspAttach
--- and let layers add servers on the `lsp.setup` hook.
function M.setup()
  -- nvim's global gr* defaults would make gr wait for timeoutlen.
  for _, lhs in ipairs({ "grn", "gra", "grr", "gri", "grt" }) do
    pcall(vim.keymap.del, "n", lhs)
  end
  pcall(vim.keymap.del, "x", "gra")

  local capabilities = M.capabilities()
  vim.lsp.config("*", { capabilities = capabilities })

  vim.api.nvim_create_autocmd("LspAttach", {
    group = vim.api.nvim_create_augroup("core.lsp", { clear = true }),
    callback = function(args)
      local client_id = args.data and args.data.client_id
      M.on_attach(client_id and vim.lsp.get_client_by_id(client_id) or nil, args.buf)
    end,
  })

  registry.run("lsp.setup", { on_attach = M.on_attach, capabilities = capabilities })

  for _, client in ipairs(vim.lsp.get_clients()) do
    for buf in pairs(client.attached_buffers or {}) do
      if vim.api.nvim_buf_is_valid(buf) then
        M.on_attach(client, buf)
      end
    end
  end
end

return M
