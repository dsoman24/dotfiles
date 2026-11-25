#!/usr/bin/env bash
# tmux-agent-api: 1
# Agent adapter for the Claude Code CLI: prints "(YOLO) [<title>]" for a pane
# running claude, or nothing. The title is the terminal title claude sets
# (tmux's pane_title) minus its leading status glyph. Disabled until
# registered, e.g. in a layer's init.conf:
#   set -agF @agent_adapters ' #{@tmux_dir}/agents/claude.sh'
# Usage: bash claude.sh <pane_pid> <pane_tty> <max_len>

AGENT_NAME=claude
AGENT_TAG=CC
# claude as a command (directly or via node), the native install
# (.../claude/versions/<version>), or the npm package's entry point.
AGENT_PROC_RE='^([^ ]*/)?(node )?([^ ]*/)?claude( |$)|^[^ ]*/claude/versions/[^/ ]+( |$)|@anthropic-ai/claude-code/'

_claude_strip_glyph() {
    local title=$1 _g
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
    printf '%s' "$title"
}

# In-process label formatter (tmux-agent-api: 1).
# Args: $1=agent_pid $2=agent_cmd $3=pane_pid $4=pane_tty $5=max $6=pane_title
agent_format_label() {
    local cmd=$2 max=${5:-50} title=$6 out=
    if [[ $cmd =~ --dangerously-skip-permissions|--permission-mode[=\ ]bypassPermissions ]]; then
        out='(YOLO) '
    fi
    title=$(_claude_strip_glyph "$title")
    title=$(proc_strip_ctrl "$title")
    title=${title:-Claude Code}
    title=$(proc_truncate "$title" "$max")
    # Escape # so the title cannot inject tmux style codes.
    _AGENT_LABEL="${out}[${title//#/##}]"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    pane_pid=$1 tty=$2 max=${3:-50}
    conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
    source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0

    proc_find_with_cmd "$pane_pid" "$tty" "$AGENT_PROC_RE" || exit 0

    # Terminal title of the pane on this tty; TMUX is set for tmux format jobs.
    title=
    IFS= read -r title < <(tmux list-panes -a -f "#{==:#{pane_tty},$tty}" -F '#{pane_title}' 2>/dev/null)

    _AGENT_LABEL=
    agent_format_label "$_PROC_PID" "$_PROC_CMD" "$pane_pid" "$tty" "$max" "$title"
    printf '%s\n' "$_AGENT_LABEL"
    exit 0
fi
