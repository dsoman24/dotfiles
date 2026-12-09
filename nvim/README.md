# nvim

Modular Neovim config on lazy.nvim. Needs Neovim 0.12+, git, a C compiler,
`tree-sitter-cli` (0.26.1+), `tar`, `curl` (treesitter parsers) and a Nerd Font.

```bash
stow nvim   # links ~/.config/nvim
nvim        # first start clones lazy.nvim and installs plugins + parsers
```

Leader is `Space`; `<leader>rc` reloads the config.

## Layout

```
init.lua            entry point
lua/core/           env-agnostic options, keymaps, layers, registry, LSP
lua/plugins/        one lazy.nvim spec per plugin
lua/<layer>/        optional layer: layer.lua (+ its own plugin specs)
```

## Light and dark

`lua/core/theme.lua` sets `background` (solarized and lualine follow). On the
machine where the `theme` shell command ran, it reads and watches
`~/.local/state/theme`, so open instances switch at once. Elsewhere inside
tmux (nvim over ssh) it follows tmux's `#{client_theme}`, set by the theme
report Cmd+Shift+T types (see `alacritty/README.md`); tmux's hook writes
`~/.local/state/tmux-theme`, which nvim watches. Without either, it asks the
terminal for its background color. All on start, on focus and on
`:ThemeSync`.

## Layers

A layer is `lua/<name>/layer.lua` returning a table; layers load
alphabetically before plugins:

```lua
return {
  enabled = function() return true end, -- does this machine qualify?
  setup = function() end,               -- runs before plugins load
  plugins = "<name>.plugins",           -- optional extra spec directory
  lockfile = false,                     -- true: use lua/<name>/lazy-lock.json
}
```

Layers reach core through `require("core.registry")`: provide
`path.display`, `reload_prefixes` or `workspace_root`, or add language
servers on the `lsp.setup` hook. `dsoman24` is the personal layer
(lua_ls, basedpyright, ruff, jdtls, clangd, texlab; each enabled only if
installed). Its formatters wrap at 80 columns unless the project has its own
config, and `:Fix` formats and writes every file changed in the jj/git
working copy, like `jj fix`.

Skip layers on a machine:

```bash
export NVIM_DISABLE_LAYERS="dsoman24"
```
