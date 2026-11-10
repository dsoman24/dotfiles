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
agents/        agent adapters and theme listeners (off by default)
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

The same script then runs each `@theme_listeners` script in the background
as `bash <listener> light|dark` (with `TMUX_CONF_DIR` set), on whichever
machine tmux runs. A listener updates one agent however that agent can take
it: write its theme file, or push the color with
`scripts/theme_osc11.sh light|dark <adapter>`, which types an OSC 11 reply
(the background color, `@theme_bg_light`/`@theme_bg_dark` in
`core/theme.conf`) into every pane the agent adapter recognizes:

```bash
#!/usr/bin/env bash
# e.g. <layer>/theme_myagent.sh, registered with
#   set -agF @theme_listeners ' #{@tmux_dir}/<layer>/theme_myagent.sh'
bash "$TMUX_CONF_DIR/scripts/theme_osc11.sh" "$1" "$TMUX_CONF_DIR/agents/myagent.sh"
```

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
| `@theme_listeners` | empty                      |

Show Claude Code and Antigravity CLI (agy) conversation titles in pane
borders (e.g. in `local.conf`):

```tmux
set -agF @agent_adapters ' #{@tmux_dir}/agents/claude.sh'
set -agF @agent_adapters ' #{@tmux_dir}/agents/agy.sh'
```

agy sets no terminal title, so its adapter finds the conversation the agy
process holds open (`presence/<id>.lock`, via `/proc` or `lsof`) and reads its
title from `~/.gemini/antigravity-cli/conversation_summaries.db` (read-only,
needs `python3`); before agy names it, the label is `[Antigravity]`.

## Layers

`dsoman24/` is the personal layer: TPM with tmux-resurrect, tmux-continuum
and tmux-fingers. TPM and the plugins install themselves into
`~/.local/share/tmux/plugins` on first start; fingers needs
`brew install tmux-fingers`.

It also registers the Claude Code theme listener
(`agents/claude_theme.sh`; elsewhere register it the same way, e.g. in
`local.conf`): on each switch it writes the custom theme
`~/.claude/themes/terminal.json` (`{"name": "Terminal", "base": "light"}`
or `"dark"`; edit `base=` in the script for `light-ansi`/`dark-ansi`, the
terminal's own 16 colors), which Claude Code reloads live. Once per machine
that runs Claude Code:

1. `mkdir -p ~/.claude/themes`
2. Press Cmd+Shift+T twice (to the other theme and back), so the file exists.
3. Restart Claude Code, then pick "Terminal" in `/theme`.

And one for the Antigravity CLI (`agents/agy_theme.sh`): it sets
`"colorScheme": "solarized light"|"solarized dark"` in
`~/.gemini/antigravity-cli/settings.json`, keeping the other settings. agy
reads that only at startup (it ignores the terminal's background and doesn't
reload the file), so a running agy keeps its colors until restarted (`agy -c`
resumes the conversation) or switched in its `/config` panel. No setup
needed.

Skip layers on a machine (set before the tmux server starts):

```bash
export TMUX_DISABLE_LAYERS="dsoman24"
```
