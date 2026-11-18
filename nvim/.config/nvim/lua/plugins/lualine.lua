-- jj support: lualine's branch component only knows git. The jj label (the
-- bookmarks on @, else its change id) is cached per repo root and refreshed
-- asynchronously, so drawing the statusline never runs jj or stats files.
local jj_label = {} -- jj root -> label
local jj_updated_at = {} -- jj root -> monotonic ms
local JJ_TTL_MS = 5000

local function jj_root(buf)
  if not vim.api.nvim_buf_is_valid(buf) or vim.bo[buf].buftype ~= "" then
    return nil
  end
  local name = vim.api.nvim_buf_get_name(buf)
  if name == "" then
    return nil
  end
  local vcs = require("core.path").vcs(name)
  return vcs and vcs.kind == "jj" and vcs.root or nil
end

local function refresh_jj(buf, force)
  local root = jj_root(buf)
  if not root or vim.fn.executable("jj") == 0 then
    return
  end
  local now = vim.uv.hrtime() / 1e6
  if not force and jj_updated_at[root] and (now - jj_updated_at[root]) < JJ_TTL_MS then
    return
  end
  jj_updated_at[root] = now
  vim.system({
    "jj",
    "log",
    "--ignore-working-copy", -- no snapshot: cheap, never takes the lock
    "--no-graph",
    "--color=never",
    "-r",
    "@",
    "-T",
    'if(bookmarks, bookmarks.join(" "), change_id.short(8))',
  }, { cwd = root, text = true }, function(res)
    if res.code == 0 then
      jj_label[root] = vim.trim(res.stdout)
      vim.schedule(function()
        vim.cmd.redrawstatus()
      end)
    else
      jj_updated_at[root] = nil
    end
  end)
end

local function in_jj()
  return jj_root(0) ~= nil
end

local jj_branch = {
  function()
    return jj_label[jj_root(0)] or ""
  end,
  icon = "\u{e725}",
  cond = in_jj,
}

-- Added/changed/removed counts come from mini.diff's buffer summary.
local function diff_source()
  local s = vim.b.minidiff_summary
  if s then
    return { added = s.add, modified = s.change, removed = s.delete }
  end
end

return {
  "nvim-lualine/lualine.nvim",
  dependencies = { "nvim-tree/nvim-web-devicons" },
  event = "VeryLazy",
  config = function(_, opts)
    require("lualine").setup(opts)
    local group = vim.api.nvim_create_augroup("plugins.lualine.jj", { clear = true })
    vim.api.nvim_create_autocmd("BufEnter", {
      group = group,
      callback = function(args)
        refresh_jj(args.buf, false)
      end,
    })
    vim.api.nvim_create_autocmd({ "FocusGained", "BufWritePost" }, {
      group = group,
      callback = function(args)
        refresh_jj(args.buf, true)
      end,
    })
    refresh_jj(vim.api.nvim_get_current_buf(), true)
  end,
  opts = {
    options = {
      -- solarized.nvim's own theme: follows 'background' (lualine reloads it
      -- on ColorScheme, which a background switch triggers).
      theme = "solarized",
      icons_enabled = true,
      globalstatus = true,
    },
    sections = {
      lualine_a = { "mode" },
      lualine_b = {
        jj_branch,
        {
          "branch",
          cond = function()
            return not in_jj()
          end,
        },
        { "diff", source = diff_source },
        "diagnostics",
      },
      lualine_c = {
        {
          function()
            return require("core.path").buf_display(0)
          end,
        },
      },
      lualine_x = { "filetype" },
      lualine_y = {},
      lualine_z = {},
    },
  },
}
