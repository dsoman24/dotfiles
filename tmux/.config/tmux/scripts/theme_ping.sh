#!/usr/bin/env bash
# A client reported a theme switch: tell nvim, the agents, and refresh tmux's
# cached OSC 10/11 colors.
# Path: scripts/theme_ping.sh
#
# Run by the client-light-theme/client-dark-theme hooks (core/theme.conf).
# Writes the theme to ~/.local/state/tmux-theme, which nvim's core/theme.lua
# watches (it then asks tmux for #{client_theme} itself), schedules a delayed
# OSC 10/11 re-query on the optional client tty so tmux 3.8 caches the reloaded
# terminal colors (Alacritty reloads theme.toml asynchronously after DSR 997),
# and runs the theme listeners (scripts/theme_listeners.sh).
# Usage: bash theme_ping.sh light|dark [client_tty]

theme=$1
client_tty=${2:-}
case $theme in light | dark) ;; *) exit 1 ;; esac

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$script_dir/lib/lock.sh" || exit 1

dir="${XDG_STATE_HOME:-$HOME/.local/state}"
tmux_atomic_write "$dir/tmux-theme" "$theme" || exit 1

# Alacritty's Cmd+Shift+T types DSR 997 immediately while `theme toggle`
# reloads theme.toml asynchronously, so tmux 3.8's immediate OSC 10/11 query
# can beat the reload and cache the old colors. Re-query after a brief wait
# (plus a retry) so tmux's OSC parser caches the new fg/bg.
if [[ -n $client_tty && ! -d $client_tty && -w $client_tty ]]; then
    (
        trap '' HUP
        for delay in 0.5 1; do
            sleep "$delay" || exit 0
            [[ ! -d $client_tty && -w $client_tty ]] || exit 0
            printf '\033]10;?\033\\\033]11;?\033\\' >>"$client_tty" || exit 0
        done
    ) </dev/null >/dev/null 2>&1 &
fi

bash "$script_dir/theme_listeners.sh" "$theme"
