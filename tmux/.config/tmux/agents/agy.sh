#!/usr/bin/env bash
# tmux-agent-api: 1
# Agent adapter for the Antigravity CLI (agy): prints "(YOLO) [<title>]" for
# a pane running agy, or nothing. agy sets no terminal title, so the title is
# its open conversation's (the presence/<id>.lock it holds, looked up in
# conversation_summaries.db), or "Antigravity" before it has one. Disabled
# until registered, e.g. in a layer's init.conf:
#   set -agF @agent_adapters ' #{@tmux_dir}/agents/agy.sh'
# Usage: bash agy.sh <pane_pid> <pane_tty> <max_len>

AGENT_NAME=agy
AGENT_TAG=AGY
# agy as a command, by name or path.
AGENT_PROC_RE='^([^ ]*/)?agy( |$)'

_agy_file_mtime() {
    if [[ -n ${_proc_linux:-} ]]; then
        stat -c %Y "$1" 2>/dev/null || echo 0
    else
        stat -f %m "$1" 2>/dev/null || echo 0
    fi
}

_agy_lock_conv_id() {
    local pid=$1 fd
    if [[ -d ${_proc_root:-/proc}/$pid/fd ]]; then
        for fd in "${_proc_root:-/proc}/$pid"/fd/*; do readlink "$fd"; done 2>/dev/null |
            sed -n 's|.*/presence/\([0-9a-f-]*\)\.lock$|\1|p' | head -n 1
    elif command -v lsof >/dev/null 2>&1; then
        lsof -a -p "$pid" -d ^txt -Fn 2>/dev/null |
            sed -n 's|^n.*/presence/\([0-9a-f-]*\)\.lock$|\1|p' | head -n 1
    fi
}

_agy_db_title() {
    local dir=$1 id=$2
    [[ -n $id ]] && command -v python3 >/dev/null 2>&1 || return 0
    # Read-only, so agy's own writes are never in the way.
    python3 - "$dir/conversation_summaries.db" "$id" 2>/dev/null <<'EOF'
import sqlite3, sys
db = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True, timeout=0.5)
row = db.execute("select title from conversation_summaries where conversation_id = ?",
                 (sys.argv[2],)).fetchone()
print(row[0] or "" if row else "")
EOF
}

# In-process label formatter (tmux-agent-api: 1).
# Args: $1=agent_pid $2=agent_cmd $3=pane_pid $4=pane_tty $5=max $6=pane_title
agent_format_label() {
    local apid=$1 cmd=$2 max=${5:-50} out= title=
    local agy_dir=${AGY_CONFIG_DIR:-$HOME/.gemini/antigravity-cli}
    local cache_dir=${XDG_CACHE_HOME:-$HOME/.cache}/tmux-agent
    local cache_file=$cache_dir/agy-${apid}.title

    if [[ $cmd =~ --dangerously-skip-permissions ]]; then
        out='(YOLO) '
    fi

    if [[ ${TMUX_AGENT_FAST_LABEL:-} == 1 ]]; then
        # Zero-fork path for agent_status.sh when @agent_label is not yet set.
        if [[ -r $cache_file ]]; then
            IFS= read -r title <"$cache_file"
        fi
        title=$(proc_strip_ctrl "$title")
        title=${title:-Antigravity}
    elif [[ ${TMUX_AGENT_BATCH:-} == 1 ]]; then
        # Batched poller path (status_agents.sh): TTL-cached SQLite lookup.
        local ttl=${AGY_TITLE_TTL:-15} mtime lid
        if [[ -r $cache_file ]]; then
            [[ -n ${_AGY_NOW:-} ]] || _AGY_NOW=$(date +%s)
            mtime=$(_agy_file_mtime "$cache_file")
            if ((_AGY_NOW - mtime < ttl)); then
                IFS= read -r title <"$cache_file"
            fi
        fi
        if [[ -z $title ]]; then
            lid=$(_agy_lock_conv_id "$apid")
            title=$(_agy_db_title "$agy_dir" "$lid")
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
    else
        # Standalone CLI path: uncached direct lookup.
        local lid
        lid=$(_agy_lock_conv_id "$apid")
        title=$(_agy_db_title "$agy_dir" "$lid")
        title=$(proc_strip_ctrl "$title")
        title=${title:-Antigravity}
    fi

    title=$(proc_truncate "$title" "$max")
    # Escape # so the title cannot inject tmux style codes.
    _AGENT_LABEL="${out}[${title//#/##}]"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    pane_pid=$1 tty=$2 max=${3:-50}
    conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
    source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0

    proc_find_with_cmd "$pane_pid" "$tty" "$AGENT_PROC_RE" || exit 0

    _AGENT_LABEL=
    agent_format_label "$_PROC_PID" "$_PROC_CMD" "$pane_pid" "$tty" "$max" ""
    printf '%s\n' "$_AGENT_LABEL"
    exit 0
fi
