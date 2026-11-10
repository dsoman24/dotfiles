#!/usr/bin/env bash
# Record the theme tmux just got from a client (light|dark), for nvim.
# Path: scripts/theme_ping.sh
#
# Run by the client-light-theme/client-dark-theme hooks (core/theme.conf).
# nvim's core/theme.lua watches this file, then asks tmux for
# #{client_theme} itself.

dir="${XDG_STATE_HOME:-$HOME/.local/state}"
mkdir -p "$dir" && printf '%s\n' "$1" > "$dir/tmux-theme"
