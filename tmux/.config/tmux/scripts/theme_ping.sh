#!/usr/bin/env bash
# A client reported a theme switch: tell nvim and the agents.
# Path: scripts/theme_ping.sh
#
# Run by the client-light-theme/client-dark-theme hooks (core/theme.conf).
# Writes the theme to ~/.local/state/tmux-theme, which nvim's core/theme.lua
# watches (it then asks tmux for #{client_theme} itself), and runs every
# script in @theme_listeners as `bash <listener> light|dark` with
# TMUX_CONF_DIR set, in the background so a slow one can't hold up the hook.
# Usage: bash theme_ping.sh light|dark

theme=$1
case $theme in light | dark) ;; *) exit 1 ;; esac

dir="${XDG_STATE_HOME:-$HOME/.local/state}"
mkdir -p "$dir" && printf '%s\n' "$theme" >"$dir/tmux-theme"

conf_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
for listener in $(tmux show -gv @theme_listeners 2>/dev/null); do
    # Detached from the hook: no shared stdin/stdout keeps run-shell waiting.
    TMUX_CONF_DIR=$conf_dir nohup bash "$listener" "$theme" \
        </dev/null >/dev/null 2>&1 &
done
exit 0
