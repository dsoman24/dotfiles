#!/usr/bin/env bash
# Batched poller for pane-border agent labels (@agent_label). Prints nothing
# to stdout; invoked from status-right once per status-interval and on
# startup/reload so pane-border-format redraws need zero forks.
# Path: scripts/status_agents.sh
# Usage: bash status_agents.sh

conf_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0
source "$conf_dir/scripts/lib/lock.sh" 2>/dev/null || true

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
declare -a p_ids p_pids p_ttys p_cur p_titles
np=0
while IFS=$'\x1f' read -r id ppid ptty cur_label ptitle; do
    [[ -n $id ]] || continue
    p_ids[np]=$id
    p_pids[np]=$ppid
    p_ttys[np]=$ptty
    p_cur[np]=$cur_label
    p_titles[np]=$ptitle
    np=$((np + 1))
    if [[ -n $ptty && $seen_ttys != *" $ptty "* ]]; then
        seen_ttys="$seen_ttys$ptty "
        tty_csv="${tty_csv:+$tty_csv,}$ptty"
    fi
done <<<"$panes_raw"
((np)) || exit 0

proc_snapshot_ttys "$tty_csv"
export TMUX_PROC_SNAPSHOT

claude_re='^([^ ]*/)?(node )?([^ ]*/)?claude( |$)|^[^ ]*/claude/versions/[^/ ]+( |$)|@anthropic-ai/claude-code/'
agy_re='^([^ ]*/)?agy( |$)'
cache_dir=${XDG_CACHE_HOME:-$HOME/.cache}/tmux-agent
ttl=${AGY_TITLE_TTL:-15}
agy_dir=${AGY_CONFIG_DIR:-$HOME/.gemini/antigravity-cli}
now=

_file_mtime() {
    if [[ -n $_proc_linux ]]; then
        stat -c %Y "$1" 2>/dev/null || echo 0
    else
        stat -f %m "$1" 2>/dev/null || echo 0
    fi
}

_strip_claude_glyph() {
    local t=$1 _g
    while [[ -n $t ]]; do
        case $t in
            ' '*) t=${t#' '} ;;
            $'\t'*) t=${t#$'\t'} ;;
            ✳*|⠐*|⠂*|⠄*|⠁*|⠈*|⠠*|⡀*|⢀*|⠋*|⠙*|⠹*|⠸*|⠼*|⠴*|⠦*|⠧*|⠇*|⠏*|⣾*|⣽*|⣻*|⢿*|⡿*|⣟*|⣯*|⣷*|⠉*|⠒*|⠤*|✻*|✽*|✶*|✢*|·*)
                for _g in ✳ ⠐ ⠂ ⠄ ⠁ ⠈ ⠠ ⡀ ⢀ ⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏ ⣾ ⣽ ⣻ ⢿ ⡿ ⣟ ⣯ ⣷ ⠉ ⠒ ⠤ ✻ ✽ ✶ ✢ ·; do
                    if [[ $t == "$_g"* ]]; then t=${t#"$_g"}; break; fi
                done
                ;;
            *) break ;;
        esac
    done
    printf '%s' "$t"
}

tmux_args=()
for ((i = 0; i < np; i++)); do
    id=${p_ids[i]}
    ppid=${p_pids[i]}
    full_tty=${p_ttys[i]}
    cur_label=${p_cur[i]}
    ptitle=${p_titles[i]}
    label=

    for adapter in $adapters; do
        case $adapter in
            */claude.sh|claude.sh)
                if proc_find_with_cmd "$ppid" "$full_tty" "$claude_re"; then
                    cmd=$_PROC_CMD
                    out=
                    if [[ $cmd =~ --dangerously-skip-permissions|--permission-mode[=\ ]bypassPermissions ]]; then
                        out='(YOLO) '
                    fi
                    title=$(_strip_claude_glyph "$ptitle")
                    title=$(proc_strip_ctrl "$title")
                    title=${title:-Claude Code}
                    title=$(proc_truncate "$title" "$max")
                    label="${out}[${title//#/##}]"
                    break
                fi
                ;;
            */agy.sh|agy.sh)
                if proc_find_with_cmd "$ppid" "$full_tty" "$agy_re"; then
                    apid=$_PROC_PID
                    cmd=$_PROC_CMD
                    out=
                    if [[ $cmd =~ --dangerously-skip-permissions ]]; then
                        out='(YOLO) '
                    fi
                    cache_file=$cache_dir/agy-${apid}.title
                    title=
                    if [[ -r $cache_file ]]; then
                        [[ -n $now ]] || now=$(date +%s)
                        mtime=$(_file_mtime "$cache_file")
                        if ((now - mtime < ttl)); then
                            IFS= read -r title <"$cache_file"
                        fi
                    fi
                    if [[ -z $title ]]; then
                        if [[ -d ${_proc_root:-/proc}/$apid/fd ]]; then
                            lid=$(for fd in "${_proc_root:-/proc}/$apid"/fd/*; do readlink "$fd"; done 2>/dev/null |
                                sed -n 's|.*/presence/\([0-9a-f-]*\)\.lock$|\1|p' | head -n 1)
                        elif command -v lsof >/dev/null 2>&1; then
                            lid=$(lsof -a -p "$apid" -d ^txt -Fn 2>/dev/null |
                                sed -n 's|^n.*/presence/\([0-9a-f-]*\)\.lock$|\1|p' | head -n 1)
                        else
                            lid=
                        fi
                        if [[ -n $lid ]] && command -v python3 >/dev/null 2>&1; then
                            title=$(python3 - "$agy_dir/conversation_summaries.db" "$lid" 2>/dev/null <<'EOF'
import sqlite3, sys
db = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True, timeout=0.5)
row = db.execute("select title from conversation_summaries where conversation_id = ?",
                 (sys.argv[2],)).fetchone()
print(row[0] or "" if row else "")
EOF
)
                        fi
                        title=$(proc_strip_ctrl "$title")
                        if [[ -n $title ]]; then
                            if declare -F tmux_atomic_write >/dev/null 2>&1; then
                                tmux_atomic_write "$cache_file" "$title" 2>/dev/null || true
                            else
                                mkdir -p "$cache_dir" 2>/dev/null
                                printf '%s\n' "$title" >"$cache_file" 2>/dev/null
                            fi
                        fi
                        title=${title:-Antigravity}
                    fi
                    title=$(proc_truncate "$title" "$max")
                    label="${out}[${title//#/##}]"
                    break
                fi
                ;;
            *)
                [[ -r $adapter ]] || continue
                out=$(TMUX_CONF_DIR=$conf_dir bash "$adapter" "$ppid" "$full_tty" "$max" 2>/dev/null)
                if [[ -n $out ]]; then
                    label=$out
                    break
                fi
                ;;
        esac
    done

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
