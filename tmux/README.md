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
terminal's background: forced by the `theme` script locally
(`alacritty/.local/bin/theme`), detected by tmux over ssh. Older tmux keeps a
fixed grey bar.

tmux reads the terminal's colors only on attach, and Alacritty doesn't
announce theme switches, so Alacritty's Cmd+Shift+T types the announcement
itself (a theme report). tmux takes it as the terminal's: it sets
`#{client_theme}` (detect mode recolours the bar) and runs its
`client-light-theme`/`client-dark-theme` hooks, which write
`~/.local/state/tmux-theme` (`scripts/theme_ping.sh`). nvim watches that
file and asks tmux for `#{client_theme}`.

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
