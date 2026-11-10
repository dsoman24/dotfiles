# alacritty

Alacritty config with Solarized dark and light palettes. Needs Alacritty 0.14+.

```bash
stow alacritty          # links ~/.config/alacritty and ~/.local/bin/theme
theme solarized-dark    # once: writes theme.toml, the colors
```

Changes apply on save; no restart needed. New windows start zsh, which
attaches tmux (see `zsh/.config/zsh/tmux.zsh`).

## Layout

```
alacritty.toml   window, font; imports the colors
themes/          one palette per file, plus its Cmd+Shift+T theme report
theme.toml       untracked: copy of the theme chosen by `theme` (gitignored)
~/.local/bin/theme   the `theme` script (plain sh, any shell)
local.toml       untracked per-machine overrides (gitignored)
```

## Themes

`theme solarized-light` copies `themes/solarized-light.toml` to
`theme.toml`; open windows reload it. `theme toggle` (also Cmd+Shift+T, which
works inside ssh sessions too) swaps light and dark; `theme` alone prints the
current one. Run it on the machine running Alacritty. If `~/.local` doesn't
exist yet, `mkdir -p ~/.local/bin` before stowing, so stow links the script
instead of the whole directory; `~/.local/bin` should be on `PATH`.

Only `theme.toml` is imported, never `themes/` itself: each theme file also
binds Cmd+Shift+T to type the theme report a terminal sends on a switch
(`ESC[?997;2n` "now light" in the dark theme, `;1n` "now dark" in the
light one), and imported bindings add up. Alacritty runs both bindings: the
toggle and the report. The report reaches tmux, also over ssh, which tells
nvim (see `tmux/README.md`). Outside tmux it is typed into whatever runs, so
press Cmd+Shift+T inside tmux. A new theme is a new file in `themes/`, with
the binding reporting the opposite theme.

## Colors

Alacritty sets `TERM=alacritty`, whose terminfo does not advertise true
color, so `tmux/.config/tmux/core/options.conf` enables `RGB` and `extkeys`
for it explicitly. Without that, neovim's solarized colors are approximated
inside tmux.
