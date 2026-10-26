# alacritty

Alacritty config with a Solarized dark palette. Needs Alacritty 0.14+.

```bash
stow alacritty    # links ~/.config/alacritty
```

Changes apply on save; no restart needed. New windows start zsh, which
attaches tmux (see `zsh/.config/zsh/tmux.zsh`).

## Layout

```
alacritty.toml   window, font, Solarized dark colors
local.toml       untracked per-machine overrides (gitignored)
```

## Colors

Alacritty sets `TERM=alacritty`, whose terminfo does not advertise true
color, so `tmux/.config/tmux/core/options.conf` enables `RGB` and `extkeys`
for it explicitly. Without that, neovim's solarized colors are approximated
inside tmux.
