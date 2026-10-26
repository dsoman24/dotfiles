local function bg(group)
  return vim.api.nvim_get_hl(0, { name = group, link = false }).bg
end

local function fg(group)
  return vim.api.nvim_get_hl(0, { name = group, link = false }).fg
end

-- Styling follows the colorscheme: bufferline re-runs this on ColorScheme.
-- The bar and the current tab use the Normal background; every other tab
-- (close icon included) sits on the CursorLine background.
local function highlights(defaults)
  local normal_bg, line_bg = bg("Normal"), bg("CursorLine")
  local hls = vim.deepcopy(defaults.highlights)
  for name, hl in pairs(hls) do
    if name == "fill" or name:match("selected$") then
      hl.bg = normal_bg
    else
      hl.bg = line_bg
    end
    if name:match("^separator") then
      hl.fg = normal_bg -- thin separators read as gaps between tabs
    end
  end
  hls.buffer_selected.fg = fg("Normal")
  hls.buffer_selected.bold = true
  hls.buffer_selected.italic = false
  return hls
end

return {
  "akinsho/bufferline.nvim",
  dependencies = { "nvim-tree/nvim-web-devicons" },
  event = "VeryLazy",
  opts = {
    options = {
      mode = "buffers",
      always_show_bufferline = true,
      tab_size = 26,
      separator_style = "thin",
      max_name_length = 30,
      -- Pad short names to 20 characters.
      name_formatter = function(buf)
        return ("%-20s"):format(buf.name)
      end,
      show_buffer_close_icons = true,
      show_close_icon = false,
      diagnostics = "nvim_lsp",
      -- Header above the explorer so tabs start right of the tree.
      offsets = {
        {
          filetype = "NvimTree",
          text = "File Explorer",
          text_align = "left",
          separator = true,
        },
      },
    },
    highlights = highlights,
  },
}
