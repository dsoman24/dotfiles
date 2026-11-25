#!/usr/bin/env bash
# Batched poller for pane-border agent labels (@agent_label). Prints nothing
# to stdout; invoked from status-right once per status-interval and on
# startup/reload so pane-border-format redraws need zero forks.
# Path: scripts/status_agents.sh
# Usage: bash status_agents.sh

conf_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0
source "$conf_dir/scripts/lib/lock.sh" 2>/dev/null || true

_resolve_adapter_src() {
    local a=$1
    if [[ -r $a ]]; then
        printf '%s\n' "$a"
        return 0
    fi
    case $a in
        */claude.sh|claude.sh)
            [[ -r $conf_dir/agents/claude.sh ]] && { printf '%s\n' "$conf_dir/agents/claude.sh"; return 0; }
            ;;
        */agy.sh|agy.sh)
            [[ -r $conf_dir/agents/agy.sh ]] && { printf '%s\n' "$conf_dir/agents/agy.sh"; return 0; }
            ;;
    esac
    return 1
}

IFS=$'\x1f' read -r adapters max < <(tmux display-message -p $'#{@agent_adapters}\x1f#{@agent_title_max}' 2>/dev/null)
[[ $max =~ ^[0-9]+$ && $max -gt 0 ]] || max=50

panes_raw=$(tmux list-panes -a -F $'#{pane_id}\x1f#{pane_pid}\x1f#{pane_tty}\x1f#{@agent_label}\x1f#{pane_title}' 2>/dev/null)
[[ -n $panes_raw ]] || exit 0

if [[ -z $adapters ]]; then
    tmux_args=()
    while IFS=$'\x1f' read -r id _ppid _tty cur_label _ptitle; do
        [[ -n $id && -n $cur_label ]] || continue
        if ((${#tmux_args[@]})); then
            tmux_args+=(";" "set-option" "-pu" "-t" "$id" "@agent_label")
        else
            tmux_args=("set-option" "-pu" "-t" "$id" "@agent_label")
        fi
    done <<<"$panes_raw"
    ((${#tmux_args[@]})) && tmux "${tmux_args[@]}" 2>/dev/null
    exit 0
fi

# Collect unique pane TTYs for a single process snapshot across all panes.
tty_csv=
seen_ttys=' '
declare -a p_ids p_pids p_ttys p_cur p_titles p_new
np=0
while IFS=$'\x1f' read -r id ppid ptty cur_label ptitle; do
    [[ -n $id ]] || continue
    p_ids[np]=$id
    p_pids[np]=$ppid
    p_ttys[np]=$ptty
    p_cur[np]=$cur_label
    p_titles[np]=$ptitle
    p_new[np]=
    np=$((np + 1))
    if [[ -n $ptty && $seen_ttys != *" $ptty "* ]]; then
        seen_ttys="$seen_ttys$ptty "
        tty_csv="${tty_csv:+$tty_csv,}$ptty"
    fi
done <<<"$panes_raw"
((np)) || exit 0

proc_snapshot_ttys "$tty_csv"
export TMUX_PROC_SNAPSHOT

# Outer loop over registered adapters: native adapters (`# tmux-agent-api: 1`)
# are sourced once and run in-process with zero forks per pane; legacy adapters
# fall back to `bash <adapter>`. First matching adapter wins per pane.
TMUX_AGENT_BATCH=1
seen_adapters=' '
for adapter in $adapters; do
    [[ $seen_adapters == *" $adapter "* ]] && continue
    seen_adapters="$seen_adapters$adapter "

    src=$(_resolve_adapter_src "$adapter") || continue
    _src_body=$(<"$src") 2>/dev/null || continue
    if [[ $_src_body == *"# tmux-agent-api: 1"* ]]; then
        AGENT_NAME=
        AGENT_TAG=
        AGENT_PROC_RE=
        unset -f agent_match agent_format_label 2>/dev/null || true
        # shellcheck source=/dev/null
        source "$src" 2>/dev/null || continue

        use_fn_match=
        declare -F agent_match >/dev/null 2>&1 && use_fn_match=1
        use_fn_label=
        declare -F agent_format_label >/dev/null 2>&1 && use_fn_label=1

        for ((i = 0; i < np; i++)); do
            [[ -z ${p_new[i]} ]] || continue
            ppid=${p_pids[i]}
            full_tty=${p_ttys[i]}
            if [[ -n $use_fn_match ]]; then
                agent_match "$ppid" "$full_tty" || continue
            elif [[ -n $AGENT_PROC_RE ]]; then
                proc_find_with_cmd "$ppid" "$full_tty" "$AGENT_PROC_RE" || continue
            else
                continue
            fi
            if [[ -n $use_fn_label ]]; then
                _AGENT_LABEL=
                agent_format_label "$_PROC_PID" "$_PROC_CMD" "$ppid" "$full_tty" "$max" "${p_titles[i]}"
                [[ -n $_AGENT_LABEL ]] && p_new[i]=$_AGENT_LABEL
            fi
        done
    else
        for ((i = 0; i < np; i++)); do
            [[ -z ${p_new[i]} ]] || continue
            out=$(TMUX_CONF_DIR=$conf_dir bash "$src" "${p_pids[i]}" "${p_ttys[i]}" "$max" 2>/dev/null)
            [[ -n $out ]] && p_new[i]=$out
        done
    fi
done

tmux_args=()
for ((i = 0; i < np; i++)); do
    id=${p_ids[i]}
    cur_label=${p_cur[i]}
    label=${p_new[i]}
    [[ $label == "$cur_label" ]] && continue
    if [[ -n $label ]]; then
        if ((${#tmux_args[@]})); then
            tmux_args+=(";" "set-option" "-p" "-t" "$id" "@agent_label" "$label")
        else
            tmux_args=("set-option" "-p" "-t" "$id" "@agent_label" "$label")
        fi
    else
        if ((${#tmux_args[@]})); then
            tmux_args+=(";" "set-option" "-pu" "-t" "$id" "@agent_label")
        else
            tmux_args=("set-option" "-pu" "-t" "$id" "@agent_label")
        fi
    fi
done

((${#tmux_args[@]})) && tmux "${tmux_args[@]}" 2>/dev/null
exit 0
