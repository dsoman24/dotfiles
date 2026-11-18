#!/usr/bin/env bash
# Agent adapter for the Claude Code CLI: prints "(YOLO) [<title>]" for a pane
# running claude, or nothing. The title is the terminal title claude sets
# (tmux's pane_title) minus its leading status glyph. Disabled until
# registered, e.g. in a layer's init.conf:
#   set -agF @agent_adapters ' #{@tmux_dir}/agents/claude.sh'
# Usage: bash claude.sh <pane_pid> <pane_tty> <max_len>

pane_pid=$1 tty=$2 max=${3:-50}
conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0

# claude as a command (directly or via node), the native install
# (.../claude/versions/<version>), or the npm package's entry point.
re='^([^ ]*/)?(node )?([^ ]*/)?claude( |$)|^[^ ]*/claude/versions/[^/ ]+( |$)|@anthropic-ai/claude-code/'
proc_find_with_cmd "$pane_pid" "$tty" "$re" || exit 0
cmd=$_PROC_CMD

out=
# Permission prompts disabled.
if [[ $cmd =~ --dangerously-skip-permissions|--permission-mode[=\ ]bypassPermissions ]]; then
    out='(YOLO) '
fi

# Terminal title of the pane on this tty; TMUX is set for tmux format jobs.
title=
IFS= read -r title < <(tmux list-panes -a -f "#{==:#{pane_tty},$tty}" -F '#{pane_title}' 2>/dev/null)

# Drop the leading status glyph (spinner, ✳) and spaces (UTF-8 & C-locale safe).
while [[ -n $title ]]; do
    case $title in
        ' '*) title=${title#' '} ;;
        $'\t'*) title=${title#$'\t'} ;;
        ✳*|⠐*|⠂*|⠄*|⠁*|⠈*|⠠*|⡀*|⢀*|⠋*|⠙*|⠹*|⠸*|⠼*|⠴*|⠦*|⠧*|⠇*|⠏*|⣾*|⣽*|⣻*|⢿*|⡿*|⣟*|⣯*|⣷*|⠉*|⠒*|⠤*|✻*|✽*|✶*|✢*|·*)
            for _g in ✳ ⠐ ⠂ ⠄ ⠁ ⠈ ⠠ ⡀ ⢀ ⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏ ⣾ ⣽ ⣻ ⢿ ⡿ ⣟ ⣯ ⣷ ⠉ ⠒ ⠤ ✻ ✽ ✶ ✢ ·; do
                if [[ $title == "$_g"* ]]; then title=${title#"$_g"}; break; fi
            done
            ;;
        *) break ;;
    esac
done

title=$(proc_strip_ctrl "$title")
title=${title:-Claude Code}
title=$(proc_truncate "$title" "$max")
# Escape # so the title cannot inject tmux style codes.
printf '%s[%s]\n' "$out" "${title//#/##}"
exit 0
