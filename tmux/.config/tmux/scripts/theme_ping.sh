#!/usr/bin/env bash
# A client reported a theme switch: tell nvim and the agents.
# Path: scripts/theme_ping.sh
#
# Run by the client-light-theme/client-dark-theme hooks (core/theme.conf).
# Writes the theme to ~/.local/state/tmux-theme, which nvim's core/theme.lua
# watches (it then asks tmux for #{client_theme} itself), and runs the theme
# listeners (scripts/theme_listeners.sh).
# Usage: bash theme_ping.sh light|dark

theme=$1
case $theme in light | dark) ;; *) exit 1 ;; esac

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$script_dir/lib/lock.sh" || exit 1

dir="${XDG_STATE_HOME:-$HOME/.local/state}"
tmux_atomic_write "$dir/tmux-theme" "$theme" || exit 1

bash "$script_dir/theme_listeners.sh" "$theme"
