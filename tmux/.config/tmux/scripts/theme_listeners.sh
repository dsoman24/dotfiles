#!/usr/bin/env bash
# Run every theme listener with the theme, in the background.
# Path: scripts/theme_listeners.sh
#
# Listeners are each registered agent's theme hook (agents/<name>_theme.sh
# next to an adapter agents/<name>.sh in @agent_adapters; agents without one
# are skipped) plus any extra scripts in @theme_listeners. Each runs as
# `bash <listener> light|dark` with TMUX_CONF_DIR set, detached so a slow one
# can't hold anything up. Listeners must be idempotent: they also run on
# every config load, which is how setup happens without a switch.
#
# Without an argument, the current theme is: the `theme` script's state file
# (the machine running Alacritty), else the theme an attached client last
# reported, else the last one tmux recorded (theme_ping.sh), else dark.
# Usage: bash theme_listeners.sh [light|dark]

conf_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
state=${XDG_STATE_HOME:-$HOME/.local/state}

current_theme() {
    local name t
    if { IFS= read -r name <"$state/theme"; } 2>/dev/null && [[ -n $name ]]; then
        [[ $name == *light ]] && echo light || echo dark
        return
    fi
    for t in $(tmux list-clients -F '#{client_theme}' 2>/dev/null) \
        $(cat "$state/tmux-theme" 2>/dev/null); do
        case $t in light | dark) echo "$t" && return ;; esac
    done
    echo dark
}

theme=${1:-$(current_theme)}
case $theme in light | dark) ;; *) exit 1 ;; esac

listeners=' '
for adapter in $(tmux show -gv @agent_adapters 2>/dev/null); do
    hook=${adapter%.sh}_theme.sh
    [[ -r $hook ]] && listeners="$listeners$hook "
done
for listener in $(tmux show -gv @theme_listeners 2>/dev/null); do
    [[ $listeners == *" $listener "* ]] || listeners="$listeners$listener "
done

for listener in $listeners; do
    # Detached: no shared stdin/stdout keeps run-shell or the caller waiting.
    TMUX_CONF_DIR=$conf_dir nohup bash "$listener" "$theme" \
        </dev/null >/dev/null 2>&1 &
done
exit 0
