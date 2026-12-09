--- LaTeX workflow: texlab build/forward-search keymaps and Skim inverse search
--- Path: lua/dsoman24/tex.lua

-- Skim's inverse search (Cmd-Shift-click) runs
--   nvim --server <socket> --remote-expr "v:lua.require'dsoman24.tex'.inverse('%file', %line)"
-- so the first Neovim that opens a .tex file listens on a fixed socket.
-- `setup_skim` writes that command into Skim's preferences.

local M = {}

-- A fixed path (stdpath("run") differs per instance); short enough for the
-- 104-byte macOS socket path limit.
M.socket = vim.fn.stdpath("cache") .. "/texlab.sock"

local displayline = "/Applications/Skim.app/Contents/SharedSupport/displayline"

local function has_skim()
  return vim.fn.executable(displayline) == 1
end

--- texlab settings: after a build, show the cursor's spot in Skim when Skim is
--- installed (-g keeps focus in the terminal). texlab's own onSave is off: it
--- cannot tell an explicit :w from core's idle autosave, so `setup` builds on
--- :w instead.
M.texlab = {
  settings = {
    texlab = {
      build = has_skim()
          and { onSave = false, forwardSearchAfter = true }
        or { onSave = false },
      forwardSearch = has_skim()
          and { executable = displayline, args = { "-g", "%l", "%p", "%f" } }
        or nil,
    },
  },
}

-- Listen on the shared socket unless another live Neovim already does. A
-- socket left behind by a crashed Neovim refuses connections and is replaced.
local function listen()
  if vim.tbl_contains(vim.fn.serverlist(), M.socket) then
    return
  end
  if pcall(vim.fn.serverstart, M.socket) then
    return
  end
  local ok, chan = pcall(vim.fn.sockconnect, "pipe", M.socket)
  if ok and chan > 0 then
    vim.fn.chanclose(chan)
    return
  end
  os.remove(M.socket)
  pcall(vim.fn.serverstart, M.socket)
end

--- Called by Skim through --remote-expr: open `file` and go to `line`.
function M.inverse(file, line)
  vim.schedule(function()
    if vim.api.nvim_win_get_config(0).relative ~= "" or vim.bo.buftype ~= "" then
      local fallback
      for _, win in ipairs(vim.api.nvim_tabpage_list_wins(0)) do
        if vim.api.nvim_win_get_config(win).relative == "" then
          fallback = fallback or win
          if vim.bo[vim.api.nvim_win_get_buf(win)].buftype == "" then
            fallback = win
            break
          end
        end
      end
      if fallback then
        vim.api.nvim_set_current_win(fallback)
      end
    end
    vim.cmd("drop " .. vim.fn.fnameescape(file))
    local count = vim.api.nvim_buf_line_count(0)
    local target = math.max(1, math.min(tonumber(line) or 1, count))
    vim.api.nvim_win_set_cursor(0, { target, 0 })
    vim.cmd("normal! zz")
  end)
  return ""
end

--- Point Skim's Sync preferences at this Neovim's socket.
function M.setup_skim()
  -- The Homebrew symlink, not v:progpath, so a Neovim upgrade does not break it.
  local nvim = vim.fn.exepath("nvim")
  if nvim == "" then
    vim.notify("TexSetupSkim: nvim not found on PATH", vim.log.levels.ERROR)
    return
  end
  local args = ('--server %s --remote-expr "luaeval(\\"require(\'dsoman24.tex\').inverse([===[%%file]===], %%line)\\")"'):format(
    vim.fn.shellescape(M.socket)
  )
  vim.fn.system({ "defaults", "write", "-app", "Skim", "SKTeXEditorPreset", "Custom" })
  vim.fn.system({ "defaults", "write", "-app", "Skim", "SKTeXEditorCommand", nvim })
  vim.fn.system({ "defaults", "write", "-app", "Skim", "SKTeXEditorArguments", "-string", args })
  vim.notify("Skim inverse search -> " .. M.socket)
end

function M.setup()
  if vim.fn.executable("texlab") == 0 then
    return
  end

  local skim = has_skim()
  if skim then
    vim.api.nvim_create_user_command("TexSetupSkim", M.setup_skim, { desc = "Configure Skim inverse search" })
  end

  local group = vim.api.nvim_create_augroup("dsoman24.tex", { clear = true })
  vim.api.nvim_create_autocmd("FileType", {
    group = group,
    pattern = { "tex", "plaintex", "bib" },
    callback = function(args)
      if skim then
        listen()
      end
      -- Build with latexmk on an explicit :w only; autosaves set
      -- vim.b.autosaving for the duration of the write.
      vim.api.nvim_clear_autocmds({ group = group, event = "BufWritePost", buffer = args.buf })
      vim.api.nvim_create_autocmd("BufWritePost", {
        group = group,
        buffer = args.buf,
        callback = function()
          if not vim.b[args.buf].autosaving and not vim.b[args.buf].fixing and vim.fn.exists(":LspTexlabBuild") == 2 then
            vim.cmd("LspTexlabBuild")
          end
        end,
      })
      local function map(lhs, cmd, desc)
        vim.keymap.set("n", lhs, "<cmd>" .. cmd .. "<cr>", { buffer = args.buf, desc = desc })
      end
      map("<leader>lb", "LspTexlabBuild", "LaTeX: build")
      map("<leader>lc", "LspTexlabCleanAuxiliary", "LaTeX: clean aux files")
      if skim then
        map("<leader>lv", "LspTexlabForward", "LaTeX: show in Skim")
        -- `open -a` activates Skim, unlike forward search's background -g.
        vim.keymap.set("n", "<leader>lo", function()
          local pdf = vim.fn.expand("%:p:r") .. ".pdf"
          if not vim.uv.fs_stat(pdf) then
            vim.notify("No PDF yet: " .. vim.fn.fnamemodify(pdf, ":~:."), vim.log.levels.WARN)
            return
          end
          vim.system({ "open", "-a", "Skim", pdf })
        end, { buffer = args.buf, desc = "LaTeX: open PDF in Skim" })
      end
    end,
  })
end

return M
