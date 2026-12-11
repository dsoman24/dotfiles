# tmux

Modular tmux config. Core requires tmux 3.5+ and bash (no plugins); `python3`
is required for popups, agent status/quota/theme hooks, and `agy`, and
`dsoman24/` adds optional TPM plugins.

```bash
stow tmux                                   # links ~/.config/tmux
tmux source-file ~/.config/tmux/tmux.conf   # or restart tmux
```

- **Navigation & editing**: prefix `C-a`; `prefix r` reloads; `|` / `-` split in cwd; `n`/`p`/`o` are single-shot while `Right`/`Left`, `H`/`J`/`K`/`L`, and `<`/`>` repeat (`-r`); `M-Tab` toggles last pane; `C-h/j/k/l` navigate tmux panes or nvim splits; `copy-mode-vi` binds `v` (select), `C-v` (block), `y` (copy & exit).
- **VCS**: `prefix g` opens the interactive read-only VCS & diff popup for `jj` and `git` (`j`/`k` move/scroll, `Enter` expand commit files / focus diff, `Tab`/`h`/`l` switch panes, `s` unified/side-by-side diff, `z` zoom, `]`/`[` hunk jump, `}`/`{` file jump, `+`/`-`/`0` context, `w` wrap/hscroll, `/` sidebar filter or diff search, `y` copy path/ID, `e` open file in current window's `$EDITOR` pane or split, `V` toggle `jj`/`git` in colocated repos, `r` refresh, `?` help, `q`/`Esc` close); `prefix v` toggles the status-bar VCS chip (off by default).
- **Agents**: `prefix a` opens the agent switcher popup (`1`–`9`/`Enter` jump, `j`/`k`, `/` filter, `p` toggle preview, `q`/`Esc` close) sorted `needs attention` → `waiting` → `working` → `idle`; `prefix u` jumps to the next urgent agent; `prefix A` toggles the clickable status-bar agent chip.

## Layout

```
tmux.conf      entry point: core, then */init.conf layers, then local.conf
core/          env-agnostic config; never edited by layers
scripts/       status bar & agent pollers, VCS popup, theme & lock helpers
agents/        agent adapters and theme/quota/status hooks (off by default)
<site>/        optional site layer: a directory with an init.conf
local.conf     untracked per-machine overrides (gitignored)
```

## Colors

On tmux 3.8+, `core/theme.conf` sets light/dark Solarized theme colors
following `~/.local/state/theme` (set by `alacritty/.local/bin/theme`) locally
or terminal background detection over SSH; older tmux keeps a fixed grey bar.
Alacritty's `Cmd+Shift+T` sends a theme report (`#{client_theme}`), firing
`client-light-theme`/`client-dark-theme` hooks (`scripts/theme_ping.sh`), which
write `~/.local/state/tmux-theme` for nvim, re-query OSC 10/11, and dispatch
`scripts/theme_listeners.sh` (also run on config loads).

## Extending

Layers (`<dir>/init.conf`, loaded alphabetically by `scripts/layers.sh`) and
`local.conf` customize core strictly through the knobs declared with inline
comments in `core/defaults.conf` (`@window_name`, `@path_display`,
`@status_vcs_*`, `@vcs_popup_diff_mode`, `@pane_active_label_style`,
`@window_tab_*`, `@window_agent_*`, `@window_bell_fg`, `@agent_chip_*`,
`@quota_chip_*`, `@status_extra`, `@agent_adapters`, `@agent_title_max`,
`@agent_switcher_preview`, `@status_agents_show`, `@theme_listeners`).

### Agents

Register adapters in `@agent_adapters` (e.g. `set -agF @agent_adapters ' #{@tmux_dir}/agents/claude.sh'`), and standalone theme scripts in `@theme_listeners`. Each drop-in `<name>` set supports:

- **`<name>.sh`** (adapter): CLI `bash <name>.sh <pane_pid> <pane_tty> <max_len>` or native `# tmux-agent-api: 1` (`BASH_SOURCE[0] == "$0"` CLI guard, `AGENT_PROC_RE` or `agent_match`, optional `AGENT_NAME`/`AGENT_TAG`, and `agent_format_label` setting `_AGENT_LABEL`). Shared helpers: `scripts/lib/proc.sh` (`proc_find`, `proc_find_with_cmd`) and `scripts/lib/lock.sh` (`tmux_with_lock`, `tmux_atomic_write`).
- **`<name>_theme.sh`** (optional): `bash <name>_theme.sh light|dark` (`TMUX_CONF_DIR` set); must be idempotent. May call `scripts/theme_osc11.sh light|dark <adapter>` (reads `@theme_bg_light`/`@theme_bg_dark`).
- **`<name>_quota.sh`** (optional): `setup|record|active|state` hook paired with `scripts/status_quota.sh` on `@status_extra`.
- **`<name>_status.sh`** (optional): `setup|record|probe` hook (or `# tmux-agent-status-api: 1` with `agent_status_probe` setting `_AGENT_STATE`, `_AGENT_REASON`, and optional `_AGENT_MODEL`/`_AGENT_CTX_PCT`) paired with `scripts/agent_status.sh`. Status-line JSON may also pipe to `bash "$TMUX_CONF_DIR/scripts/agent_status.sh" --record-statusline <agent> [tag]`.

Included adapters:
- `claude`: uses Claude's pane title + `(YOLO)` flag; `claude_theme.sh` writes `~/.claude/themes/terminal.json` (live-reloaded) and defaults `settings.json` when unset.
- `agy`: resolves the open conversation lock/title via `conversation_summaries.db`; `agy_theme.sh` sets `"colorScheme": "solarized light"|"solarized dark"` in `settings.json` (applied on startup/restart).

## Layers

`dsoman24/` enables TPM (`tmux-resurrect`, `tmux-continuum`, `tmux-fingers`;
`brew install tmux-fingers`) into `~/.local/share/tmux/plugins`, registers
`claude` and `agy`, and enables quota chips (`scripts/status_quota.sh`). Running
`claude`/`agy` sessions need one restart (`-c`) after first setup to push
`statusLine` updates.

Skip layers on a machine (before the tmux server starts):

```bash
export TMUX_DISABLE_LAYERS="dsoman24"
```
