# alacritty

Alacritty config with Solarized dark and light palettes. Needs Alacritty 0.14+.

```bash
stow alacritty    # links ~/.config/alacritty
```

Changes apply on save; no restart needed. New windows start zsh, which
attaches tmux (see `zsh/.config/zsh/tmux.zsh`).

## Layout

```
alacritty.toml   window, font; imports the colors
themes/          one palette per file (solarized-dark is the default)
theme.toml       untracked: the palette chosen by `theme` (gitignored)
local.toml       untracked per-machine overrides (gitignored)
```

## Themes

`theme solarized-light` (zsh, `zsh/.config/zsh/theme.zsh`) copies
`themes/solarized-light.toml` to `theme.toml`; open windows reload it. nvim
follows on its own, also over ssh (see `nvim/README.md`). A new theme is a
new file in `themes/`.

## Colors

Alacritty sets `TERM=alacritty`, whose terminfo does not advertise true
color, so `tmux/.config/tmux/core/options.conf` enables `RGB` and `extkeys`
for it explicitly. Without that, neovim's solarized colors are approximated
inside tmux.
