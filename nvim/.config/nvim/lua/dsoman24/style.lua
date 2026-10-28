--- Style conventions: 80-column formatter settings and a jj-fix-like :Fix
--- Path: lua/dsoman24/style.lua

-- Every server formats through core's format-on-save, so the conventions live
-- in each server's formatter settings. Project config (.editorconfig,
-- .clang-format, pyproject.toml/ruff.toml) still wins over these defaults.
--
-- :Fix formats and writes every file changed in the working copy (jj diff, or
-- git diff + untracked files), like `jj fix` on the working-copy commit.

local M = {}

M.columns = 80

local java_profile = vim.fn.stdpath("config") .. "/lua/dsoman24/java-format.xml"

-- Merged over the layer's own server settings.
M.servers = {
  -- EmmyLuaCodeStyle; an .editorconfig in the project overrides this.
  lua_ls = {
    settings = {
      Lua = {
        format = {
          enable = true,
          defaultConfig = {
            indent_style = "space",
            indent_size = "2",
            max_line_length = tostring(M.columns),
          },
        },
      },
    },
  },
  -- basedpyright has no formatter; ruff formats (and lints). Project
  -- pyproject.toml/ruff.toml settings take precedence over these.
  ruff = {
    init_options = {
      settings = {
        lineLength = M.columns,
        configurationPreference = "filesystemFirst",
      },
    },
  },
  -- Eclipse formatter profile (its built-in one wraps at 120).
  jdtls = {
    settings = {
      java = {
        format = {
          settings = {
            url = vim.uri_from_fname(java_profile),
            profile = "dsoman24",
          },
        },
      },
    },
  },
  -- clangd: no override needed. Without a .clang-format it falls back to
  -- LLVM style, which already has ColumnLimit 80.
  --
  -- tex-fmt wraps at 80 by default (brew install tex-fmt); latexindent, the
  -- fallback, only re-indents. formatterLineLength is for .bib files.
  texlab = {
    settings = {
      texlab = {
        latexFormatter = vim.fn.executable("tex-fmt") == 1 and "tex-fmt"
          or "latexindent",
        formatterLineLength = M.columns,
      },
    },
  },
}

-- Absolute paths of existing files changed in the working copy, or nil and
-- an error message.
local function changed_files(vcs)
  local cmds = vcs.kind == "jj" and { { "jj", "diff", "--name-only" } }
    or {
      { "git", "diff", "--name-only", "HEAD" },
      { "git", "ls-files", "--others", "--exclude-standard" },
    }
  local files = {}
  for _, cmd in ipairs(cmds) do
    -- Run from the root so both tools print root-relative paths.
    local out = vim.system(cmd, { cwd = vcs.root, text = true }):wait()
    if out.code ~= 0 then
      return nil, vim.trim(out.stderr)
    end
    for line in out.stdout:gmatch("[^\n]+") do
      local path = vim.fs.joinpath(vcs.root, line)
      if vim.uv.fs_stat(path) then
        files[path] = true
      end
    end
  end
  local list = vim.tbl_keys(files)
  table.sort(list)
  return list
end

-- Enabled servers (name -> executable, from the layer) that cover `ft`.
local function expected_servers(servers, ft)
  local count = 0
  for name, exe in pairs(servers) do
    local fts = (vim.lsp.config[name] or {}).filetypes or {}
    if vim.fn.executable(exe) == 1 and vim.tbl_contains(fts, ft) then
      count = count + 1
    end
  end
  return count
end

-- Wait for the buffer's language servers to attach and initialize (they
-- start asynchronously; jdtls can take a while cold); true when one of them
-- can format.
local function wait_for_formatter(servers, buf)
  local expected = expected_servers(servers, vim.bo[buf].filetype)
  if expected == 0 then
    return false
  end
  vim.wait(20000, function()
    local ready = 0
    for _, client in ipairs(vim.lsp.get_clients({ bufnr = buf })) do
      if client.initialized then
        ready = ready + 1
      end
    end
    return ready >= expected
  end, 50)
  for _, client in ipairs(vim.lsp.get_clients({ bufnr = buf })) do
    if client:supports_method("textDocument/formatting", buf) then
      return true
    end
  end
  return false
end

--- Format and write every changed file. Writing goes through core's
--- format-on-save, so the conflict-marker guard applies here too. `servers`
--- maps server name -> executable, as in the layer.
function M.fix(servers)
  local vcs = require("core.path").vcs(vim.api.nvim_buf_get_name(0))
  if not vcs then
    vim.notify("Fix: not in a jj or git repository", vim.log.levels.WARN)
    return
  end
  local files, err = changed_files(vcs)
  if not files then
    vim.notify("Fix: " .. err, vim.log.levels.ERROR)
    return
  end

  local fixed, skipped = 0, {}
  for _, path in ipairs(files) do
    local existed = vim.fn.bufnr(path) ~= -1
    local buf = vim.fn.bufadd(path)
    vim.fn.bufload(buf)
    if wait_for_formatter(servers, buf) then
      vim.api.nvim_buf_call(buf, function()
        vim.cmd("silent write")
      end)
      fixed = fixed + 1
    else
      table.insert(skipped, vim.fn.fnamemodify(path, ":~:."))
    end
    -- Leave no trace of buffers that were only opened to be fixed.
    if not existed then
      vim.api.nvim_buf_delete(buf, {})
    end
  end

  local msg = ("Fix: formatted %d file(s)"):format(fixed)
  if #skipped > 0 then
    msg = msg .. "; no formatter for:\n  " .. table.concat(skipped, "\n  ")
  end
  vim.notify(msg)
end

function M.setup(servers)
  vim.api.nvim_create_user_command("Fix", function()
    M.fix(servers)
  end, { desc = "Format files changed in the working copy" })
end

return M
