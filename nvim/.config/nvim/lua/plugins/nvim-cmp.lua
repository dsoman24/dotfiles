return {
  "hrsh7th/nvim-cmp",
  event = { "InsertEnter", "CmdlineEnter" },
  dependencies = {
    "hrsh7th/cmp-nvim-lsp",
    "hrsh7th/cmp-nvim-lua",
    "hrsh7th/cmp-path",
    "hrsh7th/cmp-buffer",
    "hrsh7th/cmp-vsnip",
    "hrsh7th/vim-vsnip",
    "onsails/lspkind.nvim",
  },
  config = function()
    local cmp = require("cmp")
    local compare = cmp.config.compare

    local function feed(keys)
      vim.api.nvim_feedkeys(vim.api.nvim_replace_termcodes(keys, true, true, true), "", true)
    end

    local buffer_source = {
      name = "buffer",
      option = {
        get_bufnrs = function()
          local buf = vim.api.nvim_get_current_buf()
          return require("core.options").is_big(buf) and {} or { buf }
        end,
      },
    }

    cmp.setup({
      enabled = function()
        return not require("core.options").is_big(0)
      end,
      snippet = {
        expand = function(args)
          vim.fn["vsnip#anonymous"](args.body)
        end,
      },
      preselect = cmp.PreselectMode.None,
      completion = { completeopt = "menu,menuone,noselect" },
      window = {
        completion = cmp.config.window.bordered(),
        documentation = cmp.config.window.bordered(),
      },
      -- Source order is the ranking: server, then paths, snippets, buffer
      -- words. Within a source the server's sortText order is kept; no
      -- client-side fuzzy re-sorting.
      sources = {
        { name = "nvim_lsp" },
        { name = "nvim_lua" },
        { name = "path" },
        { name = "vsnip" },
        buffer_source,
      },
      sorting = { comparators = { compare.sort_text, compare.order } },
      formatting = {
        format = require("lspkind").cmp_format({
          -- cmp draws lspkind's icon in its own column; drop the kind name so
          -- only the icon shows.
          before = function(_, item)
            item.kind = ""
            return item
          end,
          maxwidth = 40,
          ellipsis_char = "...",
          menu = {
            nvim_lsp = "[LSP]",
            path = "[path]",
            vsnip = "[snip]",
            buffer = "[buffer]",
            nvim_lua = "[API]",
          },
        }),
      },
      mapping = {
        ["<Tab>"] = cmp.mapping(function(fallback)
          if cmp.visible() then
            cmp.select_next_item()
          elseif vim.fn["vsnip#jumpable"](1) == 1 then
            feed("<Plug>(vsnip-jump-next)")
          else
            fallback()
          end
        end, { "i", "s" }),
        ["<S-Tab>"] = cmp.mapping(function(fallback)
          if cmp.visible() then
            cmp.select_prev_item()
          elseif vim.fn["vsnip#jumpable"](-1) == 1 then
            feed("<Plug>(vsnip-jump-prev)")
          else
            fallback()
          end
        end, { "i", "s" }),
        -- Accept only an explicitly selected item; otherwise a plain newline.
        ["<CR>"] = cmp.mapping.confirm({ select = false }),
        ["<C-Space>"] = cmp.mapping(cmp.mapping.complete(), { "i", "c" }),
        ["<C-e>"] = cmp.mapping(cmp.mapping.abort(), { "i", "c" }),
        ["<C-d>"] = cmp.mapping.scroll_docs(4),
        ["<C-u>"] = cmp.mapping.scroll_docs(-4),
      },
      experimental = { ghost_text = true },
    })

    -- Big files (> 500KB): skip completion and buffer word indexing.
    cmp.setup.filetype("bigfile", { enabled = false })

    -- Command line: menu only on demand (<C-Space>), Tab/S-Tab to move.
    local cmdline_mapping = {
      ["<C-Space>"] = { c = cmp.mapping.complete() },
      ["<C-e>"] = { c = cmp.mapping.abort() },
      ["<Tab>"] = { c = cmp.mapping.select_next_item() },
      ["<S-Tab>"] = { c = cmp.mapping.select_prev_item() },
    }
    cmp.setup.cmdline({ "/", "?" }, {
      completion = { autocomplete = false },
      mapping = cmdline_mapping,
      sources = { buffer_source },
    })
    cmp.setup.cmdline(":", {
      completion = { autocomplete = false },
      mapping = cmdline_mapping,
      sources = { { name = "path" } },
    })
  end,
}
