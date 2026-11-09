# tmux

Modular tmux config. Needs tmux 3.5+ and bash; no plugins.

```bash
stow tmux                                   # links ~/.config/tmux
tmux source-file ~/.config/tmux/tmux.conf   # or restart tmux
```

Prefix is `C-a`; `prefix r` reloads.

## Layout

```
tmux.conf      entry point: core, then */init.conf layers, then local.conf
core/          env-agnostic config; never edited by layers
scripts/       status bar VCS summary, VCS popup, process helpers
agents/        agent adapters for pane-border titles (off by default)
<site>/        optional site layer: a directory with an init.conf
local.conf     untracked per-machine overrides (gitignored)
```

## Colors

On tmux 3.8+, `core/theme.conf` fills tmux's light and dark theme colours
with Solarized and points the status bar at them, so it follows the
terminal's background: forced by the `theme` shell command locally
(`zsh/.config/zsh/theme.zsh`), detected by tmux over ssh. Older tmux keeps a
fixed grey bar.

## Extending

Layers and `local.conf` change behavior only through the knobs declared in
`core/defaults.conf`:

| Knob               | Default                    |
| ------------------ | -------------------------- |
| `@window_name`     | basename of pane directory |
| `@path_display`    | current directory, `~` for home |
| `@status_extra`    | empty                      |
| `@agent_adapters`  | empty                      |
| `@agent_title_max` | 50                         |

Show Claude Code conversation titles in pane borders (e.g. in `local.conf`):

```tmux
set -agF @agent_adapters ' #{@tmux_dir}/agents/claude.sh'
```

## Layers

`dsoman24/` is the personal layer: TPM with tmux-resurrect, tmux-continuum
and tmux-fingers. TPM and the plugins install themselves into
`~/.local/share/tmux/plugins` on first start; fingers needs
`brew install tmux-fingers`.

Skip layers on a machine (set before the tmux server starts):

```bash
export TMUX_DISABLE_LAYERS="dsoman24"
```
