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
lock_lib=$conf_dir/scripts/lib/lock.sh
source "$lock_lib" || exit 1

current_theme() {
    local name t
    if [[ -r $state/theme ]] && { IFS= read -r name <"$state/theme" || [[ -n $name ]]; }; then
        name=${name//$'\r'/}
        name=${name#"${name%%[![:space:]]*}"}
        name=${name%"${name##*[![:space:]]}"}
        if [[ -n $name ]]; then
            [[ $name == *light ]] && echo light || echo dark
            return
        fi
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
    [[ -r $hook && $listeners != *" $hook "* ]] && listeners="$listeners$hook "
done
for listener in $(tmux show -gv @theme_listeners 2>/dev/null); do
    [[ -r $listener && $listeners != *" $listener "* ]] && listeners="$listeners$listener "
done

lock_dir=$(tmux_lock_dir) || exit 1
desired_file=$lock_dir/desired-theme
tmux_atomic_write "$desired_file" "$theme" || exit 1

for listener in $listeners; do
    # Detached: no shared stdin/stdout keeps run-shell or the caller waiting.
    # Acquire per-stem lock and re-read desired-theme inside the lock so rapid
    # switches serialize cleanly and the latest requested theme always wins.
    TMUX_CONF_DIR=$conf_dir nohup bash -c '
        source "$1" || exit 1
        listener=$2 desired_file=$3 fallback=$4
        tmux_with_lock "$listener" bash -c '\''
            latest=
            if { IFS= read -r latest <"$2"; } 2>/dev/null; then :; fi
            case $latest in light | dark) ;; *) latest=$3 ;; esac
            exec bash "$1" "$latest"
        '\'' _ "$listener" "$desired_file" "$fallback"
    ' _ "$lock_lib" "$listener" "$desired_file" "$theme" \
        </dev/null >/dev/null 2>&1 &
done
exit 0
