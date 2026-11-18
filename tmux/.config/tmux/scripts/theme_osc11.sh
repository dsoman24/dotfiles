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
conf_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
export TMUX_CONF_DIR=${TMUX_CONF_DIR:-$conf_dir}

color=$(tmux show -gv "@theme_bg_$theme" 2>/dev/null)
[[ $color =~ ^#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$ ]] || exit 1
r=${BASH_REMATCH[1]} g=${BASH_REMATCH[2]} b=${BASH_REMATCH[3]}

# ESC ] 11 ; rgb:RRRR/GGGG/BBBB ESC \, as hex bytes: send-keys -H types them
# raw, even into apps using extended key modes (-l would encode some keys).
# Collapse newlines to spaces so $reply expands safely on one command line.
reply=$(printf '\033]11;rgb:%s%s/%s%s/%s%s\033\\' "$r" "$r" "$g" "$g" "$b" "$b" |
    od -An -tx1 | tr '\n' ' ')
reply=$(echo $reply)

panes=$(tmux list-panes -a -F '#{pane_id} #{pane_pid} #{pane_tty} #{pane_in_mode}' 2>/dev/null)
[[ -n $panes ]] || exit 0

source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0

tty_csv=
seen_ttys=' '
declare -a p_ids p_pids p_ttys
np=0
while read -r id pid tty in_mode; do
    [[ $in_mode == 0 && -n $id ]] || continue
    p_ids[np]=$id
    p_pids[np]=$pid
    p_ttys[np]=$tty
    np=$((np + 1))
    if [[ -n $tty && $seen_ttys != *" $tty "* ]]; then
        seen_ttys="$seen_ttys$tty "
        tty_csv="${tty_csv:+$tty_csv,}$tty"
    fi
done <<<"$panes"
((np)) || exit 0

proc_snapshot_ttys "$tty_csv"
export TMUX_PROC_SNAPSHOT

re=
case ${adapter##*/} in
    claude.sh) re='^([^ ]*/)?(node )?([^ ]*/)?claude( |$)|^[^ ]*/claude/versions/[^/ ]+( |$)|@anthropic-ai/claude-code/' ;;
    agy.sh) re='^([^ ]*/)?agy( |$)' ;;
esac

if [[ -n $re ]]; then
    tmux_cmds=()
    for ((i = 0; i < np; i++)); do
        proc_find_with_cmd "${p_pids[i]}" "${p_ttys[i]}" "$re" || continue
        id=${p_ids[i]}
        if ((${#tmux_cmds[@]})); then
            tmux_cmds+=(";" "if-shell" "-t" "$id" "-F" "#{!:#{pane_in_mode}}" "send-keys -t '$id' -H $reply")
        else
            tmux_cmds=("if-shell" "-t" "$id" "-F" "#{!:#{pane_in_mode}}" "send-keys -t '$id' -H $reply")
        fi
    done
    ((${#tmux_cmds[@]})) && tmux "${tmux_cmds[@]}" 2>/dev/null
    exit 0
fi

# Custom downstream adapters: run in parallel with TMUX_PROC_SNAPSHOT so they
# reuse the single ps snapshot with zero extra ps forks.
for ((i = 0; i < np; i++)); do
    id=${p_ids[i]} pid=${p_pids[i]} tty=${p_ttys[i]}
    (
        [[ -n $(bash "$adapter" "$pid" "$tty" 50 2>/dev/null) ]] || exit 0
        tmux if-shell -t "$id" -F '#{!:#{pane_in_mode}}' "send-keys -t '$id' -H $reply"
    ) &
done
wait
exit 0
