return {
  "nvim-treesitter/nvim-treesitter",
  branch = "main",
  -- nvim-treesitter's main branch does not support lazy-loading.
  lazy = false,
  build = ":TSUpdate",
  opts_extend = { "ensure_installed" },
  opts = {
    -- Missing parsers install themselves on first start (needs tree-sitter-cli).
    ensure_installed = {
      "markdown",
      "markdown_inline",
      "lua",
      "vim",
      "vimdoc",
      "go",
      "python",
      "cpp",
      "c",
      "java",
      "kotlin",
      "proto",
      "bash",
      "json",
      "yaml",
    },
  },
  config = function(_, opts)
    opts = opts or {}
    local ts = require("nvim-treesitter")
    local setup_opts = {}
    if opts.install_dir ~= nil then
      setup_opts.install_dir = opts.install_dir
    end
    ts.setup(setup_opts)

    local ensure = opts.ensure_installed or {}
    if #ensure > 0 and vim.fn.executable("tree-sitter") == 1 then
      local installed = {}
      local ok_inst, current = pcall(ts.get_installed)
      if ok_inst and type(current) == "table" then
        for _, lang in ipairs(current) do
          installed[lang] = true
        end
      end
      local missing = {}
      local seen = {}
      for _, lang in ipairs(ensure) do
        if not installed[lang] and not seen[lang] then
          seen[lang] = true
          table.insert(missing, lang)
        end
      end
      if #missing > 0 then
        pcall(ts.install, missing)
      end
    end

    local group = vim.api.nvim_create_augroup("core.treesitter", { clear = true })
    vim.api.nvim_create_autocmd("FileType", {
      group = group,
      pattern = "*",
      callback = function(args)
        -- Same 500KB threshold as core big-file mode; also stop built-in ftplugins.
        if require("core.options").is_big(args.buf) then
          pcall(vim.treesitter.stop, args.buf)
          return
        end
        pcall(vim.treesitter.start, args.buf)
      end,
    })
  end,
}
