local function nav(dir)
  return function()
    require("nvim-tmux-navigation")["NvimTmuxNavigate" .. dir]()
  end
end

return {
  "alexghergh/nvim-tmux-navigation",
  -- At the editor edge the keys continue into the neighbouring tmux pane;
  -- when the tmux pane is zoomed they stay inside the editor.
  opts = { disable_when_zoomed = true },
  keys = {
    { "<C-h>", nav("Left"), desc = "Focus split/pane left" },
    { "<C-j>", nav("Down"), desc = "Focus split/pane below" },
    { "<C-k>", nav("Up"), desc = "Focus split/pane above" },
    { "<C-l>", nav("Right"), desc = "Focus split/pane right" },
  },
}
