-- mini.diff source for jj workspaces: the reference text is the file in the
-- parent change (@-). Declines (returns false) outside jj so the git source
-- is tried next.
local function jj_source()
  local groups = {}
  return {
    name = "jj",
    attach = function(buf)
      if require("core.options").is_big(buf) then
        return false
      end
      local path = vim.api.nvim_buf_get_name(buf)
      if path == "" then
        return false
      end
      local vcs = require("core.path").vcs(path)
      if not vcs or vcs.kind ~= "jj" or vim.fn.executable("jj") == 0 then
        return false
      end
      local prefix = vcs.root == "/" and 2 or (#vcs.root + 2)
      local rel = path:sub(prefix):gsub("\\", "\\\\"):gsub('"', '\\"')
      local function refresh()
        vim.system({
          "jj",
          "file",
          "show",
          "--ignore-working-copy", -- no snapshot: cheap, never takes the lock
          "-r",
          "@-",
          'root-file:"' .. rel .. '"',
        }, { cwd = vcs.root, text = true }, function(res)
          vim.schedule(function()
            if groups[buf] and vim.api.nvim_buf_is_valid(buf) then
              -- Not in @- (new file): everything shows as added.
              MiniDiff.set_ref_text(buf, res.code == 0 and res.stdout or {})
            end
          end)
        end)
      end
      groups[buf] = vim.api.nvim_create_augroup("plugins.mini.jj." .. buf, { clear = true })
      -- @- changes after jj commit/new/rebase, which happen outside the editor.
      vim.api.nvim_create_autocmd({ "BufWritePost", "FocusGained" }, {
        group = groups[buf],
        buffer = buf,
        callback = refresh,
      })
      refresh()
    end,
    detach = function(buf)
      if groups[buf] then
        pcall(vim.api.nvim_del_augroup_by_id, groups[buf])
        groups[buf] = nil
      end
    end,
  }
end

-- Gutter signs in the plain sign-column color: they inform without
-- shouting, and are re-linked after every colorscheme change.
local function plain_signs()
  for _, kind in ipairs({ "Add", "Change", "Delete" }) do
    vim.api.nvim_set_hl(0, "MiniDiffSign" .. kind, { link = "SignColumn" })
  end
end

local function session_name()
  return (vim.fn.getcwd():gsub("[/\\:]", "%%"))
end

-- Real files: listed, normal buffers with a name. A single empty buffer
-- (or only the dashboard/explorer) does not count.
local function has_real_files()
  for _, buf in ipairs(vim.api.nvim_list_bufs()) do
    if vim.bo[buf].buflisted and vim.bo[buf].buftype == "" and vim.api.nvim_buf_get_name(buf) ~= "" then
      return true
    end
  end
  return false
end

return {
  "echasnovski/mini.nvim",
  event = "VeryLazy",
  config = function()
    -- Typing an opening bracket or quote inserts its partner.
    require("mini.pairs").setup()

    -- Vertical moves only; Alt-h/l (and j/k) belong to the split divider keys.
    require("mini.move").setup({
      mappings = {
        left = "",
        right = "",
        down = "<M-Down>",
        up = "<M-Up>",
        line_left = "",
        line_right = "",
        line_down = "<M-Down>",
        line_up = "<M-Up>",
      },
    })

    local diff = require("mini.diff")
    diff.setup({
      view = { style = "sign", signs = { add = "+", change = "!", delete = "-" } },
      source = { jj_source(), diff.gen_source.git() },
      mappings = {
        apply = "",
        reset = "",
        textobject = "<leader>vh", -- d<leader>vh deletes a hunk
      },
    })
    plain_signs()
    vim.api.nvim_create_autocmd("ColorScheme", {
      group = vim.api.nvim_create_augroup("plugins.mini.signs", { clear = true }),
      callback = plain_signs,
    })

    vim.keymap.set("n", "<leader>vo", function()
      local buf = vim.api.nvim_get_current_buf()
      if not diff.get_buf_data(buf) then
        diff.enable(buf)
      end
      diff.toggle_overlay(buf)
    end, { desc = "Toggle diff overlay" })
    vim.keymap.set("n", "<leader>vu", function()
      local line = vim.fn.line(".")
      diff.do_hunks(0, "reset", { line_start = line, line_end = line })
    end, { desc = "Revert hunk" })

    -- Sessions live only in the global store (no Session.vim in projects) and
    -- are never updated automatically.
    local sessions = require("mini.sessions")
    sessions.setup({ autoread = false, autowrite = false, file = "" })

    -- On quit with no active session and real files open, save one named
    -- after the working directory. Headless runs never write, so scripts
    -- cannot clobber the real session.
    vim.api.nvim_create_autocmd("VimLeavePre", {
      group = vim.api.nvim_create_augroup("plugins.mini.sessions", { clear = true }),
      callback = function()
        if vim.v.this_session == "" and #vim.api.nvim_list_uis() > 0 and has_real_files() then
          sessions.write(session_name(), { verbose = false })
        end
      end,
    })

    -- Legacy bridge for the dashboard's "restore session" key.
    _G.restore_current_workspace_session = function()
      local name = session_name()
      if sessions.detected[name] then
        sessions.read(name)
      else
        vim.notify("No session found for workspace", vim.log.levels.WARN)
      end
    end
  end,
}
