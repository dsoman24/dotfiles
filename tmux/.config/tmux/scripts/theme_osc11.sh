#!/usr/bin/env bash
# Push the terminal background color into agent panes, for theme listeners.
# Path: scripts/theme_osc11.sh
#
# Types an OSC 11 reply ("the background is now <color>") into every pane the
# agent adapter recognizes, as if the agent had asked the terminal; agents
# that read such replies at any time pick up the switch. The color is
# @theme_bg_light or @theme_bg_dark (core/theme.conf). An adapter recognizes
# a pane when it prints something for it (agents/*.sh).
# Usage: bash theme_osc11.sh light|dark <adapter>
# e.g. in a listener: bash "$TMUX_CONF_DIR/scripts/theme_osc11.sh" "$1" \
#                          "$TMUX_CONF_DIR/agents/claude.sh"

theme=$1 adapter=$2
case $theme in light | dark) ;; *) exit 1 ;; esac
[[ -r $adapter ]] || exit 1
export TMUX_CONF_DIR=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}

color=$(tmux show -gv "@theme_bg_$theme" 2>/dev/null)
[[ $color =~ ^#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$ ]] || exit 1
r=${BASH_REMATCH[1]} g=${BASH_REMATCH[2]} b=${BASH_REMATCH[3]}

# ESC ] 11 ; rgb:RRRR/GGGG/BBBB ESC \, as hex bytes: send-keys -H types them
# raw, even into apps using extended key modes (-l would encode some keys).
# Collapse newlines to spaces so $reply expands safely on one command line.
reply=$(printf '\033]11;rgb:%s%s/%s%s/%s%s\033\\' "$r" "$r" "$g" "$g" "$b" "$b" |
    od -An -tx1 | tr '\n' ' ')
reply=$(echo $reply)

# Every pane at once: the adapter's process lookups dominate, so a switch
# takes as long as the slowest pane, not the sum of all of them. Skip panes
# already in copy/view mode, and re-check #{pane_in_mode} atomically in tmux
# before send-keys so entering copy-mode during adapter lookup cannot inject.
while read -r id pid tty in_mode; do
    [[ $in_mode == 0 ]] || continue
    (
        [[ -n $(bash "$adapter" "$pid" "$tty" 50 2>/dev/null) ]] || exit 0
        tmux if-shell -t "$id" -F '#{!:#{pane_in_mode}}' "send-keys -t '$id' -H $reply"
    ) &
done < <(tmux list-panes -a -F '#{pane_id} #{pane_pid} #{pane_tty} #{pane_in_mode}' 2>/dev/null)
wait
exit 0
