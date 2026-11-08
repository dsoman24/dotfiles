#!/usr/bin/env bash
# Agent adapter for the Claude Code CLI: prints "(YOLO) [<title>]" for a pane
# running claude, or nothing. The title is the terminal title claude sets
# (tmux's pane_title) minus its leading status glyph. Disabled until
# registered, e.g. in a layer's init.conf:
#   set -agF @agent_adapters ' #{@tmux_dir}/agents/claude.sh'
# Usage: bash claude.sh <pane_pid> <pane_tty> <max_len>

pane_pid=$1 tty=$2 max=${3:-50}
source "$TMUX_CONF_DIR/scripts/lib/proc.sh" 2>/dev/null || exit 0

# claude as a command (directly or via node), the native install
# (.../claude/versions/<version>), or the npm package's entry point.
re='^([^ ]*/)?(node )?([^ ]*/)?claude( |$)|^[^ ]*/claude/versions/[^/ ]+( |$)|@anthropic-ai/claude-code/'
pid=$(proc_find "$pane_pid" "$tty" "$re") || exit 0
cmd=$(proc_cmdline "$pid")

out=
# Permission prompts disabled.
if [[ $cmd =~ --dangerously-skip-permissions|--permission-mode[=\ ]bypassPermissions ]]; then
    out='(YOLO) '
fi

# Terminal title of the pane on this tty; TMUX is set for tmux format jobs.
title=$(tmux list-panes -a -F '#{pane_tty} #{pane_title}' 2>/dev/null |
    while read -r t rest; do [[ $t == "$tty" ]] && { printf '%s' "$rest"; break; }; done)
# Drop the leading status glyph (spinner, ✳) and spaces.
title=$(printf '%s' "$title" | LC_ALL=C sed -E 's/^[^[:alnum:][(]+//')
title=${title:-Claude Code}

title=$(proc_truncate "$title" "$max")
# Escape # so the title cannot inject tmux style codes.
printf '%s[%s]\n' "$out" "${title//#/##}"
exit 0
