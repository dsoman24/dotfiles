#!/usr/bin/env bash
# Agent-agnostic status coordinator for the prefix a switcher popup,
# pane-border @agent_label, and push-driven @agent_status_chip.
# Path: scripts/agent_status.sh
#
# Subcommands:
#   --setup                Idempotently run `setup` on every <name>_status.sh
#                          companion next to adapters in @agent_adapters.
#   --mark-seen <pane_id>  Clear unread waiting -> idle on <pane_id> (leaves
#                          needs_attention and working untouched).
#   --record-statusline <agent> [tag] [pane_id]
#                          Reusable adapter helper: read standard statusLine
#                          JSON from stdin (model + context_window) and merge
#                          optional model / ctx_pct into panes/<n>.json without
#                          overwriting hook-driven state. Always exits 0.
#   --list                 Discover live agents across all tmux panes in one
#                          batched snapshot, resolve status (push state ->
#                          adapter probe -> idle), prune stale pane files, and
#                          print sorted JSON for scripts/agent_switcher.py.
#   --chip                 Render a compact clickable status-bar chip of
#                          non-zero agent counts (empty when no agents run).
#   --refresh-chip         Recompute @agent_label, @agent_status_chip, and
#                          per-window @window_agent_state in one unified pass
#                          and push changes into tmux only when changed.
#   --refresh-labels       Refresh only @agent_label across all panes (used by
#                          the scripts/status_agents.sh compatibility shim).
#   --jump-next [pane] [client]
#                          Jump directly to the next urgent agent
#                          (needs_attention -> waiting), cycling across urgent
#                          panes when invoked repeatedly from an urgent pane,
#                          clearing waiting -> idle on arrival, or showing a
#                          brief tmux message when none need attention.

conf_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
export TMUX_CONF_DIR=${TMUX_CONF_DIR:-$conf_dir}
state_dir=${XDG_STATE_HOME:-$HOME/.local/state}/tmux-agent-status
mode=${1:-}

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

_probe_pane_if_needed() {
    local idx=$1 agent_key=$2 apid=$3 acmd=$4
    local id=${p_ids[idx]} ppid=${p_pids[idx]} full_tty=${p_ttys[idx]} ptitle=${p_titles[idx]}
    local pane_file=$state_dir/panes/${id#%}.json need_probe=1 _pf_content probe_out _pst _prsn

    if [[ -r $pane_file ]]; then
        _pf_content=$(<"$pane_file") 2>/dev/null || _pf_content=
        if [[ $_pf_content == *"\"agent\": \"$agent_key\""* || $_pf_content == *"\"agent\":\"$agent_key\""* ]]; then
            case $_pf_content in
                *'"state": "needs_attention"'*|*'"state":"needs_attention"'*|\
                *'"state": "waiting"'*|*'"state":"waiting"'*|\
                *'"state": "working"'*|*'"state":"working"'*|\
                *'"state": "idle"'*|*'"state":"idle"'*)
                    need_probe=
                    ;;
            esac
        fi
    fi
    [[ -n $need_probe ]] || return 0

    if [[ -n $has_native_probe ]]; then
        if [[ -n $use_fn_probe ]]; then
            _AGENT_STATE=idle
            _AGENT_REASON=
            _AGENT_MODEL=
            _AGENT_CTX_PCT=
            agent_status_probe "$id" "$ppid" "$full_tty" "$ptitle" "$apid" "$acmd"
            p_probe_st[idx]=$_AGENT_STATE
            p_probe_rsn[idx]=$_AGENT_REASON
            p_probe_model[idx]=$_AGENT_MODEL
            p_probe_ctx[idx]=$_AGENT_CTX_PCT
        else
            p_probe_st[idx]=idle
            p_probe_rsn[idx]=
        fi
    elif [[ -r $status_hook ]]; then
        probe_out=$(TMUX_CONF_DIR=$conf_dir bash "$status_hook" probe "$id" "$ppid" "$full_tty" "$ptitle" 2>/dev/null)
        read -r _pst _prsn _ <<<"$probe_out"
        p_probe_st[idx]=$_pst
        p_probe_rsn[idx]=$_prsn
    fi
}

case $mode in
--setup)
    adapters=$(tmux show -gv @agent_adapters 2>/dev/null)
    [[ -n $adapters ]] || exit 0
    source "$conf_dir/scripts/lib/lock.sh" 2>/dev/null || true

    seen=' '
    for adapter in $adapters; do
        hook=${adapter%.sh}_status.sh
        [[ -r $hook && $seen != *" $hook "* ]] || continue
        seen="$seen$hook "
        if declare -F tmux_with_lock >/dev/null 2>&1; then
            tmux_with_lock "$hook" bash "$hook" setup >/dev/null 2>&1
        else
            bash "$hook" setup >/dev/null 2>&1
        fi
    done
    exit 0
    ;;

--mark-seen)
    [[ -n ${2:-} ]] || exit 0
    command -v python3 >/dev/null 2>&1 || exit 0
    python3 "$conf_dir/scripts/agent_status.py" --mark-seen "$2" 2>/dev/null || true
    exit 0
    ;;

--record-statusline)
    agent_arg=${2:-}
    tag_arg=${3:-}
    pane_arg=${4:-${TMUX_PANE:-}}
    [[ -n $agent_arg && -n $pane_arg ]] || exit 0
    command -v python3 >/dev/null 2>&1 || exit 0
    python3 "$conf_dir/scripts/agent_status.py" --record-statusline "$agent_arg" "$tag_arg" "$pane_arg" 2>/dev/null || true
    exit 0
    ;;

--refresh-labels|--list|--chip|--refresh-chip|--jump-next)
    arg_pane=${2:-}
    arg_client=${3:-}
    cur_session= cur_pane= cur_chip= cur_client=

    if [[ $mode == --refresh-labels ]]; then
        IFS=$'\x1f' read -r adapters max < <(tmux display-message -p $'#{@agent_adapters}\x1f#{@agent_title_max}' 2>/dev/null)
        [[ $max =~ ^[0-9]+$ && $max -gt 0 ]] || max=50
        panes_raw=$(tmux list-panes -a -F $'#{pane_id}\x1f#{pane_pid}\x1f#{pane_tty}\x1f#{@agent_label}\x1f#{pane_title}' 2>/dev/null)
        [[ -n $panes_raw ]] || exit 0
        if [[ -z $adapters ]]; then
            tmux_args=()
            while IFS=$'\x1f' read -r id _ppid _tty cur_label _ptitle; do
                [[ -n $id && -n $cur_label ]] || continue
                ((${#tmux_args[@]})) && tmux_args+=(";")
                tmux_args+=("set-option" "-pu" "-t" "$id" "@agent_label")
            done <<<"$panes_raw"
            ((${#tmux_args[@]})) && tmux "${tmux_args[@]}" 2>/dev/null
            exit 0
        fi
    else
        command -v python3 >/dev/null 2>&1 || {
            if [[ $mode == --list ]]; then
                printf '{"current_session":"","current_pane":"","current_client":"","multi_session":false,"adapters_configured":false,"agents":[]}\n'
            elif [[ $mode == --jump-next ]]; then
                c=${arg_client:-${SWITCHER_CLIENT:-}}
                if [[ -n $c ]]; then
                    tmux display-message -c "$c" "No urgent agents" 2>/dev/null || true
                else
                    tmux display-message "No urgent agents" 2>/dev/null || true
                fi
            elif [[ $mode == --refresh-chip ]]; then
                exec bash "$0" --refresh-labels
            fi
            exit 0
        }

        meta=$(tmux display-message -p $'#{@agent_adapters}\x1f#{@agent_title_max}\x1f#{session_name}\x1f#{pane_id}\x1f#{@agent_status_chip}\x1f#{client_name}' 2>/dev/null)
        IFS=$'\x1f' read -r adapters max cur_session cur_pane cur_chip cur_client <<<"$meta"
        [[ $max =~ ^[0-9]+$ && $max -gt 0 ]] || max=50
        [[ ${SWITCHER_PANE:-} == %* ]] && cur_pane=$SWITCHER_PANE
        [[ -n ${SWITCHER_CLIENT:-} && ${SWITCHER_CLIENT} != *'#{'* ]] && cur_client=$SWITCHER_CLIENT
        [[ -n $arg_pane && $arg_pane != *'#{'* ]] && cur_pane=$arg_pane
        [[ -n $arg_client && $arg_client != *'#{'* ]] && cur_client=$arg_client

        if [[ -z $adapters ]]; then
            python3 "$conf_dir/scripts/agent_status.py" --empty "$mode" "$cur_session" "$cur_pane" "$cur_client" "$cur_chip" 2>/dev/null || true
            exit 0
        fi

        panes_raw=$(tmux list-panes -a -F $'#{pane_id}\x1f#{session_name}\x1f#{window_index}\x1f#{pane_index}\x1f#{pane_pid}\x1f#{pane_tty}\x1f#{pane_current_path}\x1f#{pane_title}\x1f#{@agent_label}\x1f#{E:@window_name}\x1f#{window_id}\x1f#{@window_agent_state}' 2>/dev/null)
        if [[ -z $panes_raw ]]; then
            python3 "$conf_dir/scripts/agent_status.py" --empty-panes "$mode" "$cur_session" "$cur_pane" "$cur_client" "$cur_chip" 2>/dev/null || true
            exit 0
        fi
    fi

    source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0
    if [[ $mode == --refresh-labels || $mode == --refresh-chip ]]; then
        source "$conf_dir/scripts/lib/lock.sh" 2>/dev/null || true
        TMUX_AGENT_BATCH=1
    else
        TMUX_AGENT_FAST_LABEL=1
    fi

    tty_csv=
    seen_ttys=' '
    declare -a p_ids p_sess p_win p_pidx p_pids p_ttys p_paths p_titles p_labels p_wnames p_wids p_wstates
    declare -a p_agent p_tag p_out_label p_fresh_label p_probe_st p_probe_rsn p_probe_model p_probe_ctx
    np=0
    if [[ $mode == --refresh-labels ]]; then
        while IFS=$'\x1f' read -r id ppid ptty plabel ptitle; do
            [[ -n $id ]] || continue
            p_ids[np]=$id p_pids[np]=$ppid p_ttys[np]=$ptty p_labels[np]=$plabel p_titles[np]=$ptitle
            p_agent[np]= p_out_label[np]= p_fresh_label[np]=
            np=$((np + 1))
            if [[ -n $ptty && $seen_ttys != *" $ptty "* ]]; then
                seen_ttys="$seen_ttys$ptty "
                tty_csv="${tty_csv:+$tty_csv,}$ptty"
            fi
        done <<<"$panes_raw"
    else
        while IFS=$'\x1f' read -r id sess widx pidx ppid ptty ppath ptitle plabel pwname wid wstate; do
            [[ -n $id ]] || continue
            p_ids[np]=$id p_sess[np]=$sess p_win[np]=$widx p_pidx[np]=$pidx
            p_pids[np]=$ppid p_ttys[np]=$ptty p_paths[np]=$ppath p_titles[np]=$ptitle
            p_labels[np]=$plabel p_wnames[np]=$pwname p_wids[np]=$wid p_wstates[np]=$wstate
            p_agent[np]= p_tag[np]= p_out_label[np]= p_fresh_label[np]=
            p_probe_st[np]= p_probe_rsn[np]= p_probe_model[np]= p_probe_ctx[np]=
            [[ $id == "$cur_pane" ]] && cur_session=$sess
            np=$((np + 1))
            if [[ -n $ptty && $seen_ttys != *" $ptty "* ]]; then
                seen_ttys="$seen_ttys$ptty "
                tty_csv="${tty_csv:+$tty_csv,}$ptty"
            fi
        done <<<"$panes_raw"
    fi
    ((np)) || exit 0

    proc_snapshot_ttys "$tty_csv"
    export TMUX_PROC_SNAPSHOT

    seen_adapters=' '
    for adapter in $adapters; do
        [[ $seen_adapters == *" $adapter "* ]] && continue
        seen_adapters="$seen_adapters$adapter "

        src=$(_resolve_adapter_src "$adapter") || continue
        base=${src##*/}
        default_name=${base%.sh}
        status_hook=${src%.sh}_status.sh

        _src_body=$(<"$src") 2>/dev/null || continue
        has_native_probe= use_fn_probe=
        if [[ $mode != --refresh-labels ]]; then
            AGENT_TAG=
            unset -f agent_status_probe 2>/dev/null || true
            if [[ -r $status_hook ]]; then
                _st_body=$(<"$status_hook") 2>/dev/null || _st_body=
                if [[ $_st_body == *"# tmux-agent-status-api: 1"* ]]; then
                    # shellcheck source=/dev/null
                    source "$status_hook" 2>/dev/null && has_native_probe=1
                    declare -F agent_status_probe >/dev/null 2>&1 && use_fn_probe=1
                fi
            fi
        fi

        if [[ $_src_body == *"# tmux-agent-api: 1"* ]]; then
            AGENT_NAME= AGENT_TAG= AGENT_PROC_RE=
            unset -f agent_match agent_format_label 2>/dev/null || true
            # shellcheck source=/dev/null
            source "$src" 2>/dev/null || continue
            aname=${AGENT_NAME:-$default_name}
            atag=${AGENT_TAG:-}
            use_fn_match= use_fn_label=
            declare -F agent_match >/dev/null 2>&1 && use_fn_match=1
            declare -F agent_format_label >/dev/null 2>&1 && use_fn_label=1

            for ((i = 0; i < np; i++)); do
                [[ -z ${p_agent[i]} ]] || continue
                ppid=${p_pids[i]} full_tty=${p_ttys[i]}
                if [[ -n $use_fn_match ]]; then
                    agent_match "$ppid" "$full_tty" || continue
                elif [[ -n $AGENT_PROC_RE ]]; then
                    proc_find_with_cmd "$ppid" "$full_tty" "$AGENT_PROC_RE" || continue
                else
                    continue
                fi
                apid=$_PROC_PID acmd=$_PROC_CMD
                p_agent[i]=$aname
                p_tag[i]=$atag
                fresh=
                if [[ -n $use_fn_label ]] && { [[ $mode == --refresh-labels || $mode == --refresh-chip ]] || [[ -z ${p_labels[i]} ]]; }; then
                    _AGENT_LABEL=
                    agent_format_label "$apid" "$acmd" "$ppid" "$full_tty" "$max" "${p_titles[i]}"
                    fresh=$_AGENT_LABEL
                fi
                if [[ $mode == --refresh-labels ]]; then
                    p_out_label[i]=$fresh
                else
                    p_fresh_label[i]=$fresh
                    p_out_label[i]=${p_labels[i]:-${fresh:-[$aname]}}
                    _probe_pane_if_needed "$i" "$aname" "$apid" "$acmd"
                fi
            done
        else
            for ((i = 0; i < np; i++)); do
                [[ -z ${p_agent[i]} ]] || continue
                ppid=${p_pids[i]} full_tty=${p_ttys[i]}
                out=$(TMUX_CONF_DIR=$conf_dir bash "$src" "$ppid" "$full_tty" "$max" 2>/dev/null)
                [[ -n $out ]] || continue
                p_agent[i]=$default_name
                p_tag[i]=${AGENT_TAG:-}
                p_fresh_label[i]=$out
                p_out_label[i]=${p_labels[i]:-$out}
                if [[ $mode == --refresh-labels ]]; then
                    p_out_label[i]=$out
                else
                    _probe_pane_if_needed "$i" "$default_name" "" ""
                fi
            done
        fi
    done

    if [[ $mode == --refresh-labels ]]; then
        tmux_args=()
        for ((i = 0; i < np; i++)); do
            id=${p_ids[i]} cur_label=${p_labels[i]} label=${p_out_label[i]}
            [[ $label == "$cur_label" ]] && continue
            ((${#tmux_args[@]})) && tmux_args+=(";")
            if [[ -n $label ]]; then
                tmux_args+=("set-option" "-p" "-t" "$id" "@agent_label" "$label")
            else
                tmux_args+=("set-option" "-pu" "-t" "$id" "@agent_label")
            fi
        done
        ((${#tmux_args[@]})) && tmux "${tmux_args[@]}" 2>/dev/null
        exit 0
    fi

    {
        for ((i = 0; i < np; i++)); do
            if [[ -n ${p_wids[i]} ]]; then
                printf 'W\0%s\0%s\0' "${p_wids[i]}" "${p_wstates[i]}"
            fi
            if [[ $mode == --refresh-chip && ${p_fresh_label[i]} != "${p_labels[i]}" ]]; then
                printf 'L\0%s\0%s\0' "${p_ids[i]}" "${p_fresh_label[i]}"
            fi
            [[ -n ${p_agent[i]} ]] || continue
            printf 'P\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0%s\0' \
                "${p_ids[i]}" "${p_sess[i]}" "${p_win[i]}" "${p_pidx[i]}" \
                "${p_agent[i]}" "${p_out_label[i]}" "${p_paths[i]}" \
                "${p_probe_st[i]}" "${p_probe_rsn[i]}" "${p_tag[i]}" \
                "${p_wnames[i]}" "${p_probe_model[i]}" "${p_probe_ctx[i]}" "${p_wids[i]}"
        done
    } | python3 "$conf_dir/scripts/agent_status.py" --process "$mode" "$cur_session" "$cur_pane" "$max" "$cur_client" "$cur_chip"
    exit 0
    ;;
esac
exit 1
