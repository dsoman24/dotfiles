return {
  "folke/trouble.nvim",
  cmd = "Trouble",
  opts = {},
  -- <leader>x is reserved for merge-conflict actions; lists live under <leader>d.
  keys = {
    { "<leader>dw", "<cmd>Trouble diagnostics toggle<cr>", desc = "Diagnostics (all)" },
    { "<leader>dd", "<cmd>Trouble diagnostics toggle filter.buf=0<cr>", desc = "Diagnostics (buffer)" },
    { "<leader>dl", "<cmd>Trouble loclist toggle<cr>", desc = "Location list" },
    { "<leader>dq", "<cmd>Trouble qflist toggle<cr>", desc = "Quickfix list" },
  },
}
