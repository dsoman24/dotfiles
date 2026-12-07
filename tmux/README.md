# tmux

Modular tmux config. Needs tmux 3.5+ and bash; no plugins.

```bash
stow tmux                                   # links ~/.config/tmux
tmux source-file ~/.config/tmux/tmux.conf   # or restart tmux
```

Prefix is `C-a`; `prefix r` reloads. Window/pane navigation (`n`/`p`/`o`) is
single-shot while `Right`/`Left`, `H`/`J`/`K`/`L`, and `<`/`>` repeat (`-r`);
`copy-mode-vi` binds `v` (select), `C-v` (block select), and `y` (copy & exit);
`prefix g` opens a scrollable VCS popup (`j`/`k` scroll, `/` filter, `r` refresh,
`q`/`Esc` close), `prefix v` toggles
the status-bar VCS chip (hidden by default), `prefix a` opens an interactive
agent status switcher popup (`1`–`9`/`Enter` jump, `j`/`k` move, `/` filter,
`p` toggle preview, `q`/`Esc` close) listing live agents across all panes in
priority order (`needs attention` → `waiting` → `working` → `idle`),
`prefix u` jumps straight to the next urgent agent (`needs attention` → `waiting`,
cycling when pressed repeatedly), and
`prefix A` toggles the clickable status-bar agent count chip (shown by default
when agents are running; clicking it also opens `prefix a`).

## Layout

```
tmux.conf      entry point: core, then */init.conf layers, then local.conf
core/          env-agnostic config; never edited by layers
scripts/       status bar & agent pollers, VCS popup, theme & lock helpers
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

The same script then runs the theme listeners (`scripts/theme_listeners.sh`),
on whichever machine tmux runs; they also run on every config load with the
current theme, which is how agents set themselves up without a switch.

## Extending

Layers and `local.conf` change behavior only through the knobs declared in
`core/defaults.conf`:

| Knob                       | Default                    |
| -------------------------- | -------------------------- |
| `@window_name`             | basename of pane directory |
| `@path_display`            | current directory, `~` for home |
| `@status_vcs_show`         | `0` (hidden; `prefix v` toggles) |
| `@status_vcs_style`        | `bg=colour250,fg=black` (Solarized slate in `theme.conf`) |
| `@pane_active_label_style` | `bg=cyan,fg=white` (`bg=themecyan,fg=#fdf6e3` in `theme.conf`) |
| `@window_agent_attn_style` | `bg=colour52,fg=white` (Solarized light/dark rose tint in `theme.conf`) |
| `@window_agent_attn_fg`    | `fg=colour217,bold` (Solarized light/dark ruby/coral in `theme.conf`) |
| `@window_agent_wait_fg`    | `fg=yellow` (Solarized light/dark amber in `theme.conf`) |
| `@window_agent_work_fg`    | `fg=cyan` (Solarized light/dark teal in `theme.conf`) |
| `@window_agent_idle_fg`    | `fg=colour250` (Solarized light/dark muted grey in `theme.conf`) |
| `@window_bell_fg`          | `fg=red,bold` (Solarized light/dark coral/red in `theme.conf`) |
| `@status_extra`            | empty                      |
| `@agent_adapters`          | empty                      |
| `@agent_title_max`         | 50                         |
| `@agent_switcher_preview`  | `0` (hidden; `p` toggles in `prefix a`) |
| `@status_agents_show`      | `1` (shown; `prefix A` toggles; click chip for `prefix a`) |
| `@theme_listeners`         | empty                      |

### Agents

An agent is a drop-in set in `agents/` (or any directory, e.g. a layer's):

- `<name>.sh`, the adapter: `bash <name>.sh <pane_pid> <pane_tty> <max_len>`
  prints a label (`[title]`) for a pane running the agent, else nothing.
  `scripts/lib/proc.sh` finds the agent's process (`proc_find`). On start/reload
  and every `status-interval` (via `status-right` when `@agent_adapters` is
  non-empty), `scripts/status_agents.sh` polls all panes in one batch and
  updates each pane's `@agent_label` (with `#` escaped as `##`), so pane
  border redraws incur zero per-pane forks.
- `<name>_theme.sh`, optional, the theme hook: `bash <name>_theme.sh
  light|dark` makes the agent follow the terminal however it can (write its
  theme setting, or push the color with `scripts/theme_osc11.sh light|dark
  <adapter>`, which types an OSC 11 reply, `@theme_bg_light`/`@theme_bg_dark`,
  into the panes the adapter recognizes). It runs on every theme switch and
  config load (`TMUX_CONF_DIR` set), so it must be safe to repeat; it sets
  the agent up the first time.
- `<name>_quota.sh`, optional, the quota hook (`setup|record|active|state`),
  paired with `scripts/status_quota.sh` on `@status_extra`: records remaining
  quota buckets pushed to the agent's `statusLine` command into
  `~/.local/state/tmux-quota/<name>.json` and renders a side-by-side status
  chip per active agent (`AGY: 3P 42%  GEM 84%`) showing up to the 3 lowest
  categories, sorted left-to-right in increasing `%` remaining (green `>=50%`,
  yellow `<50%`, red `<25%`).
- `<name>_status.sh`, optional, the status hook (`setup|record|probe`), paired
  with `scripts/agent_status.sh` and the `prefix a` popup
  (`scripts/agent_switcher.py`): `setup` runs automatically after layers load,
  `record` normalizes agent lifecycle events into per-pane state files under
  `~/.local/state/tmux-agent-status/panes/` (`needs_attention`, `waiting`,
  `working`, `idle`), and `probe` provides a pull fallback before hooks fire.
  Adapters without a `_status.sh` companion still appear in `prefix a` (as
  `idle`). Focusing a `waiting` (unread) pane automatically transitions it to
  `idle` via zero-fork `@agent_unread`-guarded hooks in `core/agents.conf`, and
  state transitions / pane exits push-update the clickable `@agent_status_chip`
  in `status-right` and each window's highest-urgency `@window_agent_state` tab
  indicator (`●` with a theme-aware rose tint for `needs_attention`, `◉` for
  `waiting`, subtle `◐` for `working`, muted `○` for `idle`, with active states
  superseding raw BEL `!` on agent windows) immediately (reconciled every 5s on
  `status-interval`).
- **Native zero-fork adapter API** (recommended for layer/work adapters; used
  by `claude` and `agy` too):
  - In `<name>.sh`, add `# tmux-agent-api: 1`, guard the standalone CLI block
    with `if [[ ${BASH_SOURCE[0]} == "$0" ]]; then ... fi`, declare
    `AGENT_PROC_RE` (or `agent_match()`), optional `AGENT_NAME` / `AGENT_TAG`,
    and `agent_format_label <apid> <acmd> <ppid> <tty> <max> <pane_title>`
    (setting `_AGENT_LABEL`). `status_agents.sh`, `agent_status.sh`, and
    `status_quota.sh` source it once per refresh for zero forks per pane.
  - In `<name>_status.sh`, add `# tmux-agent-status-api: 1`, guard the CLI
    block with `[[ ${BASH_SOURCE[0]} == "$0" ]] || return 0`, and optionally
    define `agent_status_probe <pane_id> <ppid> <tty> <pane_title> <apid> <acmd>`
    (setting `_AGENT_STATE`, `_AGENT_REASON`, and optional `_AGENT_MODEL` /
    `_AGENT_CTX_PCT`, or omit for zero-fork `idle`).
  - **Optional model & context % metadata**: any adapter can populate optional
    `"model"` (string) and `"ctx_pct"` (`0..100`) fields in
    `~/.local/state/tmux-agent-status/panes/<n>.json` — either directly, via
    `_AGENT_MODEL`/`_AGENT_CTX_PCT` in `agent_status_probe`, or by piping its
    `statusLine` JSON into
    `bash "$TMUX_CONF_DIR/scripts/agent_status.sh" --record-statusline <agent> [tag]`
    (which merges `model` and `context_window` without touching hook-driven
    state). `prefix a` displays them right-aligned next to the agent tag when
    present and omits them cleanly for adapters that don't report them.

Registering the adapter enables its pane title and theme hook (e.g. in a layer
or `local.conf`):

```tmux
set -agF @agent_adapters ' #{@tmux_dir}/agents/claude.sh'
```

`@theme_listeners` takes extra listeners that belong to no adapter.

Included:

- `claude`: the label is Claude Code's terminal title, `(YOLO)` when
  permission prompts are off. The hook writes the custom theme
  `~/.claude/themes/terminal.json` ("Terminal", base `light` or `dark`; edit
  `base=` for `light-ansi`/`dark-ansi`, the terminal's own 16 colors), which
  Claude Code reloads live, and selects it in `~/.claude/settings.json` when
  no theme is set there (another theme picked in `/theme` stays). A Claude
  Code that was already running before the first setup needs one restart.
- `agy` (Antigravity CLI): it sets no terminal title, so the adapter finds
  the conversation the process holds open (`presence/<id>.lock`, via `/proc`
  or `lsof`) and reads its title from
  `~/.gemini/antigravity-cli/conversation_summaries.db` (read-only, needs
  `python3`); `[Antigravity]` before agy names it. The hook sets
  `"colorScheme": "solarized light"|"solarized dark"` in agy's
  `settings.json`; agy reads it only at startup, so a running agy keeps its
  colors until restarted (`agy -c` resumes) or switched in its `/config`.

## Layers

`dsoman24/` is the personal layer: TPM with tmux-resurrect, tmux-continuum
and tmux-fingers. TPM and the plugins install themselves into
`~/.local/share/tmux/plugins` on first start; fingers needs
`brew install tmux-fingers`.

It registers the `claude` and `agy` agents and adds their quota chips
(`scripts/status_quota.sh`) to the far right of the status bar. Already-running
`claude` or `agy` sessions need one restart (`claude -c` / `agy -c`) after the
first setup to begin pushing `statusLine` quota updates.

Skip layers on a machine (set before the tmux server starts):

```bash
export TMUX_DISABLE_LAYERS="dsoman24"
```
