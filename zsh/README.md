# zsh

Modular zsh config on oh-my-zsh.

```bash
stow zsh    # links ~/.zshrc and ~/.config/zsh
exec zsh
```

Needs oh-my-zsh at `~/.oh-my-zsh`.

## Layout

```
.zshrc                    entry point: env, omz, aliases, theme, local.zsh, tmux
.config/zsh/env.zsh       PATH and editor
.config/zsh/omz.zsh       oh-my-zsh, theme, plugins
.config/zsh/aliases.zsh   aliases
.config/zsh/theme.zsh     `theme <name>`: switch Alacritty + nvim colors
.config/zsh/tmux.zsh      attach to the tmux session "session"
.config/zsh/omz/themes/   dsoman24 prompt theme
.config/zsh/local.zsh     untracked per-machine overrides (gitignored)
```
