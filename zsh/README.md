# zsh

Modular zsh config on oh-my-zsh.

```bash
stow zsh    # links ~/.zshrc and ~/.config/zsh
exec zsh
```

Needs oh-my-zsh at `~/.oh-my-zsh`.

## Layout

```
.zshrc                    entry point: env, omz, vi, theme, layers, local.zsh,
                          tmux
.config/zsh/env.zsh       PATH and editor
.config/zsh/omz.zsh       oh-my-zsh, theme, plugins
.config/zsh/vi.zsh        vi mode, with [I]/[N]/[V]/[V-L] in the prompt
.config/zsh/theme.zsh     completion for `theme` (alacritty/.local/bin)
.config/zsh/tmux.zsh      attach to the tmux session "session" (opt-in)
.config/zsh/omz/themes/   dsoman24 prompt theme
.config/zsh/<layer>/      optional layer: layer.zsh (+ its own files)
.config/zsh/local.zsh     untracked per-machine overrides (gitignored)
```

## Layers

Like the nvim layers: every `.config/zsh/<name>/layer.zsh` is sourced,
alphabetically, after the shared modules and before `local.zsh`. A layer that
doesn't apply on a machine can `return` early.

`dsoman24` is the personal layer: its aliases (`v`, `cl`, `js`), and opting
in to attaching every new terminal to the tmux session "session"
(`ZSH_TMUX_ATTACH=1`). Without it, zsh never starts tmux on its own;
`local.zsh` can also set or unset the flag.

Skip layers on a machine (in `~/.zshenv`, since it is read before `.zshrc`):

```bash
export ZSH_DISABLE_LAYERS="dsoman24"
```
