#!/usr/bin/env bash
# Agent adapter for the Antigravity CLI (agy): prints "(YOLO) [<title>]" for
# a pane running agy, or nothing. agy sets no terminal title, so the title is
# its open conversation's (the presence/<id>.lock it holds, looked up in
# conversation_summaries.db), or "Antigravity" before it has one. Disabled
# until registered, e.g. in a layer's init.conf:
#   set -agF @agent_adapters ' #{@tmux_dir}/agents/agy.sh'
# Usage: bash agy.sh <pane_pid> <pane_tty> <max_len>

pane_pid=$1 tty=$2 max=${3:-50}
conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0

# agy as a command, by name or path.
proc_find_with_cmd "$pane_pid" "$tty" '^([^ ]*/)?agy( |$)' || exit 0
pid=$_PROC_PID
cmd=$_PROC_CMD

out=
# Permission prompts disabled.
if [[ $cmd =~ --dangerously-skip-permissions ]]; then
    out='(YOLO) '
fi

# Open files of the agy process: /proc where there is one, else lsof on regular fds.
open_files() {
    if [[ -d ${_proc_root:-/proc}/$pid/fd ]]; then
        for fd in "${_proc_root:-/proc}/$pid"/fd/*; do readlink "$fd"; done 2>/dev/null
    elif command -v lsof >/dev/null 2>&1; then
        lsof -a -p "$pid" -d ^txt -Fn 2>/dev/null | sed -n 's/^n//p'
    fi
}

dir=${AGY_CONFIG_DIR:-$HOME/.gemini/antigravity-cli}
id=$(open_files | sed -n 's|.*/presence/\([0-9a-f-]*\)\.lock$|\1|p' | head -n 1)
title=
if [[ -n $id ]] && command -v python3 >/dev/null 2>&1; then
    # Read-only, so agy's own writes are never in the way.
    title=$(python3 - "$dir/conversation_summaries.db" "$id" 2>/dev/null <<'EOF'
import sqlite3, sys
db = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True, timeout=0.5)
row = db.execute("select title from conversation_summaries where conversation_id = ?",
                 (sys.argv[2],)).fetchone()
print(row[0] or "" if row else "")
EOF
)
fi
title=$(proc_strip_ctrl "$title")
title=${title:-Antigravity}

title=$(proc_truncate "$title" "$max")
# Escape # so the title cannot inject tmux style codes.
printf '%s[%s]\n' "$out" "${title//#/##}"
exit 0
